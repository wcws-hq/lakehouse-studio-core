// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Button, Chip, Input, Select, toast } from "@/components/shell";
import { Field, Modal } from "@/components/admin/ui";
import { ExpiryInput, NO_EXPIRY, expiryBody, expiryPatch, expiryProblem, type Expiry } from "./ExpiryInput";
import { PrincipalPicker } from "./PrincipalPicker";
import { RolePicker } from "./RolePicker";
import type { Assignment, Effect, ScopeType } from "./types";
import { relativeTime } from "./time";
import { rbacApi, useRegistry } from "./useRbac";

const PENDING_TEXT = "A second administrator has to approve this before it takes effect. Find it on the Approvals tab.";

function EffectChooser({ value, onChange }: { value: Effect; onChange: (e: Effect) => void }) {
  return (
    <div>
      <div role="group" aria-label="Effect" className="flex gap-2">
        <Chip selected={value === "allow"} onClick={() => onChange("allow")}>Allow</Chip>
        <Chip selected={value === "deny"} onClick={() => onChange("deny")}>Deny</Chip>
      </div>
      <p className="mt-1.5 text-[12px] text-[var(--muted)]">
        {value === "allow"
          ? "Gives the person every permission in the role."
          : "Deny wins over any allow. The permissions in this role are removed from the person, even when another role or group grants them. The workspace owner can never be denied."}
      </p>
    </div>
  );
}

type Defaults = { principalIds?: string[]; scope?: ScopeType; workspace?: string; /** The scope and workspace cannot be changed (the dialog is opened from one workspace's page). */ lockScope?: boolean };

/** Give a role to one person or group, or to many at once (`bulk`). Asks for scope, allow or deny, and an optional expiry. */
export function AssignDialog({ bulk, defaults, onClose, onDone }: { bulk?: boolean; defaults?: Defaults; onClose: () => void; onDone: () => void }) {
  const registry = useRegistry();
  const [principals, setPrincipals] = useState<string[]>(defaults?.principalIds ?? []);
  const [roles, setRoles] = useState<string[]>([]);
  const [scope, setScope] = useState<ScopeType>(defaults?.scope ?? "workspace");
  const [workspace, setWorkspace] = useState(defaults?.workspace ?? "");
  const [effect, setEffect] = useState<Effect>("allow");
  const [expiry, setExpiry] = useState<Expiry>(NO_EXPIRY);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const slug = workspace || registry.data?.active_workspace || "";
  const problem = expiryProblem(expiry);
  const ready = principals.length > 0 && roles.length === 1 && !problem && (scope === "account" || !!slug);

  async function submit() {
    setBusy(true);
    const common = { role_id: roles[0], scope_type: scope, scope_id: scope === "account" ? null : slug, effect, ...expiryBody(expiry), note: note.trim() };
    try {
      if (bulk) {
        const r = await rbacApi.assignBulk({ ...common, principal_ids: principals });
        const parts = [`${r.created} created`, r.pending ? `${r.pending} waiting for approval` : "", r.failed.length ? `${r.failed.length} failed` : ""].filter(Boolean);
        if (r.failed.length) toast.warning(`${parts.join(", ")}. ${r.failed.slice(0, 3).map((f) => f.error).join("; ")}`);
        else toast.success(parts.join(", "));
        if (r.pending) toast.info(PENDING_TEXT);
      } else {
        const r = await rbacApi.assign({ ...common, principal_id: principals[0] });
        if ("pending" in r) toast.info(`Request sent. ${PENDING_TEXT}`);
        else toast.success(`${r.role_name} ${effect === "deny" ? "denied to" : "given to"} ${r.principal_display || r.principal_name}`);
      }
      onDone();
      onClose();
    } catch { setBusy(false); }
  }

  return (
    <Modal title={bulk ? "Assign a role to many" : "Assign a role"} onClose={onClose} width={600}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} disabled={!ready} onClick={() => void submit()}>{effect === "deny" ? "Deny role" : bulk ? `Assign to ${principals.length || "selected"}` : "Assign"}</Button></>}>
      <Field label={bulk ? "People and groups" : "Person, service principal or group"} required>
        <PrincipalPicker value={principals} onChange={setPrincipals} multiple={bulk} />
      </Field>
      <Field label="Role" required><RolePicker value={roles} onChange={setRoles} scope={scope} /></Field>
      {!defaults?.lockScope && <div>
        <div className="mb-1 font-medium">Scope</div>
        <div role="group" aria-label="Scope" className="flex flex-wrap items-center gap-2">
          <Chip selected={scope === "workspace"} onClick={() => setScope("workspace")}>One workspace</Chip>
          <Chip selected={scope === "account"} onClick={() => setScope("account")}>Account (all workspaces)</Chip>
          {scope === "workspace" && (
            <Select aria-label="Workspace" className="w-[200px]" value={slug} onChange={setWorkspace}
              options={(registry.data?.workspaces ?? []).map((w) => ({ value: w.slug, label: w.name }))} />
          )}
        </div>
        <p className="mt-1.5 text-[12px] text-[var(--muted)]">{scope === "account" ? "Applies in every workspace and is the only scope that can carry account permissions." : "Applies only in the chosen workspace."}</p>
      </div>}
      <div><div className="mb-1 font-medium">Effect</div><EffectChooser value={effect} onChange={setEffect} /></div>
      <div><div className="mb-1 font-medium">Expires</div><ExpiryInput value={expiry} onChange={setExpiry} maxDays={registry.data?.settings.max_assignment_days} /></div>
      <Field label="Note" hint="Optional. Why this access is needed."><Input value={note} maxLength={200} onChange={(e) => setNote(e.target.value)} wrapperClassName="w-full" /></Field>
    </Modal>
  );
}

/** Change or clear when an assignment expires. */
export function EditExpiryDialog({ assignment, onClose, onDone }: { assignment: Assignment; onClose: () => void; onDone: () => void }) {
  const registry = useRegistry();
  const [expiry, setExpiry] = useState<Expiry>(NO_EXPIRY);
  const [busy, setBusy] = useState(false);
  async function save() {
    setBusy(true);
    try { await rbacApi.updateAssignment(assignment.id, expiryPatch(expiry)); toast.success("Expiry updated"); onDone(); onClose(); } catch { setBusy(false); }
  }
  return (
    <Modal title="Change expiry" onClose={onClose} width={480}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} disabled={!!expiryProblem(expiry)} onClick={() => void save()}>Save</Button></>}>
      <p><b>{assignment.role_name}</b> for <b>{assignment.principal_display || assignment.principal_name}</b>. {assignment.expires_at ? `Now ${assignment.expired ? "expired" : "expires"} ${relativeTime(assignment.expires_at)}.` : "Now never expires."}</p>
      <ExpiryInput value={expiry} onChange={setExpiry} maxDays={registry.data?.settings.max_assignment_days} />
    </Modal>
  );
}
