// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { api } from "@/app/lib";
import { PickList } from "@/components/admin/ui";
import { Badge, Button, Dialog, toast } from "@/components/shell";
import type { Meta, Policy, PrincipalKind } from "./types";

/** Choose the users, groups and roles a policy applies to. No selection means everyone. */
export default function AssignDialog({ meta, policy, onClose, onSaved }: { meta: Meta; policy: Policy; onClose: () => void; onSaved: () => void }) {
  const items = [
    ...meta.principals.users.map((p) => ({ id: `user:${p.id}`, label: p.name, sub: `user, ${p.detail}` })),
    ...meta.principals.groups.map((p) => ({ id: `group:${p.id}`, label: p.name, sub: `group, ${p.detail}` })),
    ...meta.principals.roles.map((p) => ({ id: `role:${p.id}`, label: p.name, sub: "role" })),
  ];
  const known = new Set(items.map((i) => i.id));
  const [selected, setSelected] = useState(policy.assignments.map((a) => `${a.kind}:${a.id}`).filter((k) => known.has(k)));
  const [busy, setBusy] = useState(false);

  async function save() {
    setBusy(true);
    try {
      const entries = selected.map((s) => { const i = s.indexOf(":"); return { kind: s.slice(0, i) as PrincipalKind, id: s.slice(i + 1) }; });
      await api(`/api/policies/compute/${policy.id}/assignments`, { method: "PUT", body: JSON.stringify({ entries }) });
      toast.success(`Assignments saved for ${policy.name}`);
      onSaved();
    } catch (e) {
      toast.error(e);
      setBusy(false);
    }
  }

  return (
    <Dialog title={`Assign ${policy.name}`} onClose={onClose} width={560}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} onClick={() => void save()}>Save</Button></>}>
      <div className="grid gap-3">
        <div className="flex items-start gap-3">
          <Badge tone={selected.length === 0 ? "ok" : "info"} dot className="mt-0.5 shrink-0">{selected.length === 0 ? "Everyone" : `${selected.length} selected`}</Badge>
          <p className="text-[var(--muted)]">
            {selected.length === 0
              ? "Nothing is selected, so this policy applies to everyone. Select users, groups or roles to limit it to them."
              : `This policy applies only to the ${selected.length} selected ${selected.length === 1 ? "principal" : "principals"}. Clear the selection to apply it to everyone.`}
          </p>
        </div>
        <PickList items={items} selected={selected} onChange={setSelected} placeholder="Search users, groups and roles" />
      </div>
    </Dialog>
  );
}
