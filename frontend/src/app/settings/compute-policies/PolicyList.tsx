// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { FlaskConical, Pencil, Plus, ShieldCheck, Trash2, Users } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { READ_ONLY_REASON, useCanChange, useHasPermission } from "@/components/auth/session";
import { ConfirmDialog, Toggle } from "@/components/admin/ui";
import { Toolbar } from "@/components/admin/SettingsShell";
import { Badge, Button, Dialog, EmptyState, IconButton, Table, toast, type Column } from "@/components/shell";
import AssignDialog from "./AssignDialog";
import TestPanel from "./TestPanel";
import type { Meta, Policy } from "./types";

const ADMIN_ONLY = "Only workspace admins can change compute policies.";

function AssignmentSummary({ policy }: { policy: Policy }) {
  if (policy.assignments.length === 0) return <Badge tone="ok">Everyone</Badge>;
  const first = policy.assignments[0];
  const more = policy.assignments.length - 1;
  return (
    <span className="flex items-center gap-1.5">
      <Badge tone="info" className="min-w-0 max-w-[150px] truncate">{first.kind}: {first.name}</Badge>
      {more > 0 && <span className="shrink-0 text-[12px] text-[var(--muted)]" title={policy.assignments.map((a) => `${a.kind}: ${a.name}`).join(", ")}>+{more} more</span>}
    </span>
  );
}

function RuleSummary({ policy }: { policy: Policy }) {
  const forbid = policy.rules.filter((r) => r.effect === "forbid").length;
  const permit = policy.rules.length - forbid;
  if (policy.rules.length === 0) return <span className="text-[var(--muted)]">None</span>;
  return (
    <span className="flex items-center gap-1.5">
      <span className="tnum mr-0.5">{policy.rules.length}</span>
      {forbid > 0 && <Badge tone="err">{forbid} forbid</Badge>}
      {permit > 0 && <Badge tone="ok">{permit} permit</Badge>}
    </span>
  );
}

export default function PolicyList({ policies, meta, onCreate, onEdit, reload }: {
  policies: Policy[]; meta: Meta; onCreate: () => void; onEdit: (p: Policy) => void; reload: () => void;
}) {
  const [busyId, setBusyId] = useState<string | null>(null);
  const isAdmin = useHasPermission("admin.manage"); // creating, editing, enabling, assigning and deleting a policy need it; the server answers 403 otherwise
  const canTest = useCanChange(); // the simulator is a POST, refused (403) to a read-only role
  const [disabling, setDisabling] = useState<Policy | null>(null);
  const [assigning, setAssigning] = useState<Policy | null>(null);
  const [deleting, setDeleting] = useState<Policy | null>(null);
  const [testing, setTesting] = useState<Policy | "all" | null>(null);

  async function setEnabled(p: Policy, enabled: boolean) {
    setBusyId(p.id);
    try {
      await api(`/api/policies/compute/${p.id}`, { method: "PUT", body: JSON.stringify({ enabled }) });
      toast.success(`Policy ${p.name} ${enabled ? "enabled" : "disabled"}`);
      reload();
    } catch (e) {
      toast.error(e);
    } finally {
      setBusyId(null);
    }
  }

  const onlyBaseline = policies.every((p) => p.builtin);

  const columns: Column<Policy>[] = [
    { key: "name", header: "Name", width: "26%", cell: (p) => (
      <span className="flex items-center gap-2">
        <span className="min-w-0 whitespace-normal break-words py-1 font-semibold" title={p.name}>{p.name}</span>
        {p.builtin && <Badge tone="info" className="shrink-0">Built in</Badge>}
        {!p.builtin && !p.form && <Badge className="shrink-0">Cedar text</Badge>}
      </span>
    ) },
    { key: "description", header: "Description", cell: (p) => <span className="line-clamp-2 whitespace-normal break-words text-[var(--muted)]" title={p.description || undefined}>{p.description || "-"}</span> },
    { key: "enabled", header: "Enabled", width: "104px", cell: (p) => (
      <Toggle checked={p.enabled} disabled={busyId === p.id || !isAdmin} label={`Enable ${p.name}`} onChange={(v) => (p.builtin && !v ? setDisabling(p) : void setEnabled(p, v))} />
    ) },
    { key: "rules", header: "Rules", width: "15%", cell: (p) => <RuleSummary policy={p} /> },
    { key: "applies", header: "Applies to", width: "17%", cell: (p) => <AssignmentSummary policy={p} /> },
    { key: "actions", className: "sticky right-0 bg-[var(--bg)] shadow-[-14px_0_12px_-8px_var(--bg)]", header: <span className="sr-only">Actions</span>, width: "136px", align: "right", cell: (p) => (
      <span className="inline-flex items-center justify-end gap-0.5">
        {!p.builtin && <IconButton size="sm" label={isAdmin ? `Edit ${p.name}` : ADMIN_ONLY} icon={<Pencil />} disabled={!isAdmin} onClick={() => onEdit(p)} />}
        <IconButton size="sm" label={isAdmin ? `Assign ${p.name}` : ADMIN_ONLY} icon={<Users />} disabled={!isAdmin} onClick={() => setAssigning(p)} />
        <IconButton size="sm" label={canTest ? `Test ${p.name}` : READ_ONLY_REASON} icon={<FlaskConical />} disabled={!canTest} onClick={() => setTesting(p)} />
        {!p.builtin && <IconButton size="sm" label={isAdmin ? `Delete ${p.name}` : ADMIN_ONLY} icon={<Trash2 />} disabled={!isAdmin} onClick={() => setDeleting(p)} />}
      </span>
    ) },
  ];

  return (
    <div>
      <Toolbar right={<>
        <Button icon={<FlaskConical />} disabled={!canTest} title={canTest ? undefined : READ_ONLY_REASON} onClick={() => setTesting("all")}>Test policies</Button>
        <Button variant="primary" icon={<Plus />} disabled={!isAdmin} title={isAdmin ? undefined : ADMIN_ONLY} onClick={onCreate}>Create policy</Button>
      </>}>
        <span className="text-[13px] font-semibold">{policies.length} {policies.length === 1 ? "policy" : "policies"}</span>
      </Toolbar>
      <Table className="[&_table]:min-w-[760px]" columns={columns} rows={policies} rowKey={(p) => p.id} />
      {onlyBaseline && (
        <EmptyState className="mt-6 rounded-xl border border-dashed border-[var(--control-border)]" art="list" title="No rules yet"
          description="Only the baseline policy exists, which allows every compute action, so nothing is restricted. Create a policy and add a rule, for example the largest warehouse size or the allowed regions, and choose who it applies to. You can run a test request before relying on it."
          action={<Button variant="primary" icon={<ShieldCheck />} disabled={!isAdmin} title={isAdmin ? undefined : ADMIN_ONLY} onClick={onCreate}>Create the first policy</Button>} />
      )}

      {disabling && (
        <ConfirmDialog title="Disable the baseline policy?" confirmLabel="Disable baseline" danger
          onClose={() => setDisabling(null)} onConfirm={() => api(`/api/policies/compute/${disabling.id}`, { method: "PUT", body: JSON.stringify({ enabled: false }) }).then(() => { toast.success(`Policy ${disabling.name} disabled`); reload(); })}
          body={<div className="space-y-2">
            <p><strong>The workspace becomes default deny.</strong> The baseline policy is the only thing that permits compute actions by default.</p>
            <p>Once it is off, creating, editing or starting SQL warehouses, launching cloud instances, connecting cloud accounts, configuring engines and choosing a host for a job task are all refused for everyone unless another enabled policy permits them.</p>
            <p>You can switch it back on here at any time.</p>
          </div>} />
      )}
      {deleting && (
        <ConfirmDialog title={`Delete ${deleting.name}?`} confirmLabel="Delete policy" danger
          onClose={() => setDeleting(null)} onConfirm={() => api(`/api/policies/compute/${deleting.id}`, { method: "DELETE" }).then(() => { toast.success(`Policy ${deleting.name} deleted`); reload(); })}
          body={<p>This removes the policy and its assignments. Requests it blocked are allowed again straight away.</p>} />
      )}
      {assigning && <AssignDialog meta={meta} policy={assigning} onClose={() => setAssigning(null)} onSaved={() => { setAssigning(null); reload(); }} />}
      {testing && (
        <Dialog title={testing === "all" ? "Test policies" : `Test ${testing.name}`} width={900} onClose={() => setTesting(null)}
          footer={<Button onClick={() => setTesting(null)}>Close</Button>}>
          {testing === "all"
            ? <TestPanel meta={meta} />
            : <TestPanel meta={meta} policyId={testing.id} getDraft={() => Promise.resolve(testing.cedar)}
                intro="Runs this policy as it is saved, even while it is disabled, together with the other enabled policies." />}
        </Dialog>
      )}
    </div>
  );
}
