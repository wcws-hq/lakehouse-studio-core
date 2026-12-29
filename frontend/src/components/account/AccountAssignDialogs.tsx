// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Button, Chip, Input, Select, toast } from "@/components/shell";
import { ErrorBanner, Field, Modal, PickList } from "@/components/admin/ui";
import { ExpiryInput, NO_EXPIRY, expiryBody, expiryPatch, expiryProblem, type Expiry } from "@/components/rbac/ExpiryInput";
import type { Approval, Assignment, Effect, RbacRole, ScopeType } from "@/components/rbac/types";
import { relativeTime } from "@/components/rbac/time";
import { accountRbacApi, useAccountPrincipals, type AccountRegistry } from "./AccountRbac";

const PENDING_TEXT = "A second administrator has to approve this before it takes effect. Find it on the Approvals tab.";

type Defaults = { scope: ScopeType; workspace: string };

/** Give a role to one person, group or service principal, or to many at once (`bulk`), at account scope or in one workspace. */
export function AssignDialog({ bulk, defaults, roles, registry, onClose, onDone }:
  { bulk?: boolean; defaults: Defaults; roles: RbacRole[]; registry: AccountRegistry | null; onClose: () => void; onDone: () => void }) {
  const principals = useAccountPrincipals();
  const [picked, setPicked] = useState<string[]>([]);
  const [role, setRole] = useState("");
  const [scope, setScope] = useState<ScopeType>(defaults.scope);
  const [workspace, setWorkspace] = useState(defaults.workspace);
  const [effect, setEffect] = useState<Effect>("allow");
  const [expiry, setExpiry] = useState<Expiry>(NO_EXPIRY);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const slug = workspace || registry?.workspaces[0]?.slug || "";
  const ready = picked.length > 0 && !!role && !expiryProblem(expiry) && (scope === "account" || !!slug);

  async function submit() {
    setBusy(true);
    const common = { role_id: role, scope_type: scope, scope_id: scope === "account" ? null : slug, effect, ...expiryBody(expiry), note: note.trim() };
    try {
      if (bulk) {
        const r = await accountRbacApi.assignBulk({ ...common, principal_ids: picked });
        const parts = [`${r.created} created`, r.pending ? `${r.pending} waiting for approval` : "", r.failed.length ? `${r.failed.length} failed` : ""].filter(Boolean);
        if (r.failed.length) toast.warning(`${parts.join(", ")}. ${r.failed.slice(0, 3).map((f) => f.error).join("; ")}`);
        else toast.success(parts.join(", "));
        if (r.pending) toast.info(PENDING_TEXT);
      } else {
        const r = await accountRbacApi.assign({ ...common, principal_id: picked[0] });
        if ("pending" in r) toast.info(`Request sent. ${PENDING_TEXT}`);
        else toast.success(`${r.role_name} ${effect === "deny" ? "denied to" : "given to"} ${r.principal_display || r.principal_name}`);
      }
      onDone();
      onClose();
    } catch { setBusy(false); }
  }

  return (
    <Modal title={bulk ? "Assign a role to many" : "Assign a role"} onClose={onClose} width={620} dismissOnBackdrop={false}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" loading={busy} disabled={!ready} onClick={() => void submit()}>{effect === "deny" ? "Deny role" : bulk ? `Assign to ${picked.length || "selected"}` : "Assign"}</Button></>}>
      <Field label={bulk ? "Users, groups and service principals" : "User, group or service principal"} required>
        <>
          {principals.error && <ErrorBanner>{principals.error}</ErrorBanner>}
          <PickList placeholder="Filter by name" selected={picked}
            onChange={(ids) => setPicked(bulk ? ids : ids.slice(-1))}
            items={principals.items.map((p) => ({ id: p.id, label: p.label, sub: p.sub }))} />
        </>
      </Field>
      <Field label="Role" required>
        <Select aria-label="Role" className="w-full" value={role} onChange={setRole} placeholder="Choose a role"
          options={roles.map((r) => ({ value: r.id, label: r.name, description: r.description }))} />
      </Field>
      <div>
        <div className="mb-1 font-medium">Scope</div>
        <div role="group" aria-label="Scope" className="flex flex-wrap items-center gap-2">
          <Chip selected={scope === "account"} onClick={() => setScope("account")}>Account (all workspaces)</Chip>
          <Chip selected={scope === "workspace"} onClick={() => setScope("workspace")}>One workspace</Chip>
          {scope === "workspace" && (
            <Select aria-label="Workspace" className="w-[200px]" value={slug} onChange={setWorkspace} options={(registry?.workspaces ?? []).map((w) => ({ value: w.slug, label: w.name }))} />
          )}
        </div>
        <p className="mt-1.5 text-[12px] text-[var(--muted)]">{scope === "account" ? "Applies in every workspace and is the only scope that can carry account permissions, such as Account Admin." : "Applies only in the chosen workspace."}</p>
      </div>
      <div>
        <div className="mb-1 font-medium">Effect</div>
        <div role="group" aria-label="Effect" className="flex gap-2">
          <Chip selected={effect === "allow"} onClick={() => setEffect("allow")}>Allow</Chip>
          <Chip selected={effect === "deny"} onClick={() => setEffect("deny")}>Deny</Chip>
        </div>
        <p className="mt-1.5 text-[12px] text-[var(--muted)]">
          {effect === "allow" ? "Gives the person every permission in the role." : "Deny wins over any allow. The permissions in this role are removed from the person even when another role or group grants them. The workspace owner can never be denied."}
        </p>
      </div>
      <div><div className="mb-1 font-medium">Expires</div><ExpiryInput value={expiry} onChange={setExpiry} maxDays={registry?.settings.max_assignment_days} /></div>
      <Field label="Note" hint="Optional. Why this access is needed."><Input value={note} maxLength={200} onChange={(e) => setNote(e.target.value)} wrapperClassName="w-full" /></Field>
    </Modal>
  );
}

/** Change or clear when an assignment expires. */
export function EditExpiryDialog({ assignment, maxDays, onClose, onDone }: { assignment: Assignment; maxDays?: number; onClose: () => void; onDone: () => void }) {
  const [expiry, setExpiry] = useState<Expiry>(NO_EXPIRY);
  const [busy, setBusy] = useState(false);
  async function save() {
    setBusy(true);
    try { await accountRbacApi.updateAssignment(assignment.id, expiryPatch(expiry)); toast.success("Expiry updated"); onDone(); onClose(); } catch { setBusy(false); }
  }
  return (
    <Modal title="Change expiry" onClose={onClose} width={480}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} disabled={!!expiryProblem(expiry)} onClick={() => void save()}>Save</Button></>}>
      <p><b>{assignment.role_name}</b> for <b>{assignment.principal_display || assignment.principal_name}</b>. {assignment.expires_at ? `Now ${assignment.expired ? "expired" : "expires"} ${relativeTime(assignment.expires_at)}.` : "Now never expires."}</p>
      <ExpiryInput value={expiry} onChange={setExpiry} maxDays={maxDays} />
    </Modal>
  );
}

/** Approve or reject a role request that waits for a second administrator. */
export function DecisionDialog({ approval, approve, onClose, onDone }: { approval: Approval; approve: boolean; onClose: () => void; onDone: () => void }) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  async function go() {
    setBusy(true);
    try { await accountRbacApi.decide(approval.id, approve, reason.trim()); toast.success(approve ? "Approved and assigned" : "Request rejected"); onDone(); onClose(); } catch { setBusy(false); }
  }
  return (
    <Modal title={approve ? "Approve request" : "Reject request"} onClose={onClose} width={500}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant={approve ? "primary" : "danger"} loading={busy} disabled={!approve && !reason.trim()} onClick={() => void go()}>{approve ? "Approve" : "Reject"}</Button></>}>
      <p>{approval.summary}</p>
      <Field label={approve ? "Reason (optional)" : "Reason"} required={!approve}><Input value={reason} maxLength={300} autoFocus onChange={(e) => setReason(e.target.value)} wrapperClassName="w-full" /></Field>
    </Modal>
  );
}
