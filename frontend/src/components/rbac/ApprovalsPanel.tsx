// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Check as CheckIcon, X } from "lucide-react";
import { useState } from "react";
import { Badge, Button, EmptyState, Input, Table, toast, type Column } from "@/components/shell";
import { Section, SettingRow } from "@/components/admin/SettingsShell";
import { ErrorBanner, Field, Modal, Toggle, fmtTime } from "@/components/admin/ui";
import type { Approval } from "./types";
import { relativeTime } from "./time";
import { rbacApi, useApprovals, useMe, useRbacSettings } from "./useRbac";

const TONE = { pending: "warn", approved: "ok", rejected: "err" } as const;

function DecisionDialog({ approval, approve, onClose, onDone }: { approval: Approval; approve: boolean; onClose: () => void; onDone: () => void }) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  async function go() {
    setBusy(true);
    try { await rbacApi.decide(approval.id, approve, reason.trim()); toast.success(approve ? "Approved and assigned" : "Request rejected"); onDone(); onClose(); } catch { setBusy(false); }
  }
  return (
    <Modal title={approve ? "Approve request" : "Reject request"} onClose={onClose} width={500}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant={approve ? "primary" : "danger"} loading={busy} disabled={!approve && !reason.trim()} onClick={() => void go()}>{approve ? "Approve" : "Reject"}</Button></>}>
      <p>{approval.summary}</p>
      <Field label={approve ? "Reason (optional)" : "Reason"} required={!approve}><Input value={reason} maxLength={300} autoFocus onChange={(e) => setReason(e.target.value)} wrapperClassName="w-full" /></Field>
    </Modal>
  );
}

function PolicySettings({ canManage }: { canManage: boolean }) {
  const settings = useRbacSettings();
  const [days, setDays] = useState<string | null>(null);
  const s = settings.data;
  if (!s) return settings.error ? <ErrorBanner onRetry={settings.reload}>{settings.error}</ErrorBanner> : null;
  async function save(body: Parameters<typeof rbacApi.saveSettings>[0]) {
    await rbacApi.saveSettings(body);
    toast.success("Access settings saved");
    settings.reload();
  }
  const draft = days ?? String(s.max_assignment_days);
  const valid = Number.isInteger(Number(draft)) && Number(draft) >= 0 && Number(draft) <= 3650 && draft.trim() !== "";
  return (
    <Section title="Approval policy" description="Guardrails for handing out administrative roles (those holding admin.manage, identity.manage or account.admin).">
      <SettingRow title="Require a second administrator" description="Giving an administrative role waits until another administrator approves it. Nobody can approve their own request.">
        <Toggle label="Require administrator approval" checked={s.require_admin_approval} disabled={!canManage} onChange={(v) => { save({ require_admin_approval: v }).catch(() => undefined); }} />
      </SettingRow>
      <SettingRow title="Longest administrative assignment" description="Administrative roles given without an expiry end after this many days. 0 means no limit.">
        <Input aria-label="Maximum assignment days" type="number" min={0} max={3650} value={draft} disabled={!canManage} wrapperClassName="w-24" onChange={(e) => setDays(e.target.value)} />
        <Button variant="primary" disabled={!canManage || !valid || Number(draft) === s.max_assignment_days} onClick={() => { save({ max_assignment_days: Number(draft) }).then(() => setDays(null)).catch(() => undefined); }}>Save</Button>
      </SettingRow>
    </Section>
  );
}

/** Pending, approved and rejected role requests, with approve and reject (reason), plus the two approval settings. */
export function ApprovalsPanel({ canManage, onDecided }: { canManage: boolean; onDecided: () => void }) {
  const approvals = useApprovals();
  const me = useMe();
  const [deciding, setDeciding] = useState<{ approval: Approval; approve: boolean } | null>(null);

  const columns: Column<Approval>[] = [
    { key: "summary", header: "Request", width: "42%", cell: (a) => <span title={a.summary}>{a.summary}</span> },
    { key: "status", header: "Status", width: "110px", cell: (a) => <Badge tone={TONE[a.status]} dot>{a.status[0].toUpperCase() + a.status.slice(1)}</Badge> },
    { key: "by", header: "Requested by", cell: (a) => <span>{a.requested_by} <span className="text-[var(--muted)]" title={fmtTime(a.created_at)}>{relativeTime(a.created_at)}</span></span> },
    { key: "decision", header: "Decision", cell: (a) => (a.decided_by ? <span title={a.reason ?? undefined}>{a.decided_by}{a.reason ? `: ${a.reason}` : ""}</span> : <span className="text-[var(--muted)]">Waiting</span>) },
    { key: "act", header: <span className="sr-only">Actions</span>, width: "190px", align: "right", cell: (a) => {
      if (a.status !== "pending") return null;
      const own = a.requested_by_id === me.data?.id;
      return (
        <span className="flex justify-end gap-1.5" title={own ? "Another administrator has to decide your own request" : undefined}>
          <Button size="sm" icon={<CheckIcon />} disabled={!canManage || own} onClick={() => setDeciding({ approval: a, approve: true })}>Approve</Button>
          <Button size="sm" variant="danger" icon={<X />} disabled={!canManage || own} onClick={() => setDeciding({ approval: a, approve: false })}>Reject</Button>
        </span>
      );
    } },
  ];

  return (
    <>
      <PolicySettings canManage={canManage} />
      {approvals.error && <ErrorBanner onRetry={approvals.reload}>{approvals.error}</ErrorBanner>}
      <Table columns={columns} rows={approvals.data ?? []} rowKey={(a) => a.id} density="dense" minWidth={900} loading={!approvals.data && !approvals.error}
        empty={approvals.error ? null : <EmptyState art="list" title="No requests" description="Requests appear here when a role needs a second administrator." />} />
      {deciding && <DecisionDialog {...deciding} onClose={() => setDeciding(null)} onDone={() => { approvals.reload(); onDecided(); }} />}
    </>
  );
}
