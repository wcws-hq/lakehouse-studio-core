// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type ReactNode } from "react";
import { Activity, MoreHorizontal, Pencil, Trash2 } from "lucide-react";
import { Badge, Button, Dialog, Menu, Table, Tooltip, toast, type Column } from "@/components/shell";
import { fmtAgo } from "@/components/jobs/ui";
import { Toggle } from "@/components/admin/ui";
import { send } from "../shared";
import { SEVERITY_ORDER, SEVERITY_TONE, schedule, type CollectResult, type Monitor } from "./types";

const LAST: Record<NonNullable<Monitor["last_status"]>, { tone: "ok" | "warn" | "err"; text: string }> = {
  ok: { tone: "ok", text: "Collected" }, partial: { tone: "warn", text: "Partly collected" }, error: { tone: "err", text: "Failed" },
};

/** Monitors of the workspace with their schedule, last collection and open anomalies. Clicking a row shows its timeline. */
export function MonitorsTable({ monitors, selectedId, loading, error, onSelect, onEdit, onChanged }:
  { monitors: Monitor[]; selectedId: number | null; loading: boolean; error: ReactNode; onSelect: (m: Monitor) => void; onEdit: (m: Monitor) => void; onChanged: () => void }) {
  const [busy, setBusy] = useState<number | null>(null);
  const [deleting, setDeleting] = useState<Monitor | null>(null);

  const collect = async (m: Monitor) => {
    setBusy(m.id);
    try {
      const r = await send<CollectResult>("POST", `/api/anomalies/monitors/${m.id}/collect`);
      const skipped = Object.keys(r.skipped).length;
      toast.success(`Collected ${r.collected} metrics${r.new_anomalies ? `, ${r.new_anomalies} new anomal${r.new_anomalies === 1 ? "y" : "ies"}` : ""}${skipped ? `, ${skipped} skipped` : ""}`);
    } catch { /* api() already showed the server's message */ } finally { setBusy(null); onChanged(); }
  };
  const toggle = async (m: Monitor, enabled: boolean) => {
    setBusy(m.id);
    try { await send("PUT", `/api/anomalies/monitors/${m.id}`, { enabled }); } catch { /* shown by api() */ } finally { setBusy(null); onChanged(); }
  };
  const remove = async (m: Monitor) => {
    setBusy(m.id);
    try {
      await send("DELETE", `/api/anomalies/monitors/${m.id}`);
      toast.success(`Monitor of ${m.table} deleted`);
      setDeleting(null);
    } catch { /* shown by api() */ } finally { setBusy(null); onChanged(); }
  };

  const columns: Column<Monitor>[] = [
    { key: "table", header: "Table", width: "22%", cell: (m) => <><div className="mono truncate" title={m.table}>{m.table}</div><div className="text-[12px] text-[var(--muted)]">{m.detector === "ecod" ? "ECOD" : "Isolation Forest"}, {m.sensitivity} sensitivity</div></> },
    { key: "metrics", header: "Metrics", width: "8%", cell: (m) => m.metrics.length },
    { key: "schedule", header: "Schedule", width: "12%", cell: (m) => schedule(m) },
    {
      key: "last", header: "Last collection", width: "20%", className: "whitespace-normal",
      cell: (m) => {
        if (!m.last_run_at) return <span className="text-[var(--muted)]">{m.enabled ? "Starting..." : "Never"}</span>;
        const s = LAST[m.last_status ?? "ok"];
        return <><div className="flex items-center gap-2"><Badge tone={s.tone}>{s.text}</Badge><span className="text-[var(--muted)]">{fmtAgo(m.last_run_at)}</span></div>{m.last_error && <div className="mt-1 line-clamp-2 text-[12px] text-[var(--muted)]">{m.last_error}</div>}</>;
      },
    },
    {
      key: "open", header: "Open anomalies", width: "15%",
      cell: (m) => {
        const shown = SEVERITY_ORDER.filter((s) => m.open[s]);
        return shown.length ? <span className="flex flex-wrap gap-1">{shown.map((s) => <Badge key={s} tone={SEVERITY_TONE[s]}>{m.open[s]} {s}</Badge>)}</span> : <span className="text-[var(--muted)]">None</span>;
      },
    },
    { key: "enabled", header: "Enabled", width: "96px", cell: (m) => <span onClick={(e) => e.stopPropagation()}><Toggle checked={m.enabled} label={`Collect ${m.table} on schedule`} disabled={!m.can_manage || busy === m.id} onChange={(v) => void toggle(m, v)} /></span> },
    {
      key: "actions", header: "", width: "88px", align: "right",
      cell: (m) => (
        <span className="inline-flex items-center gap-1" onClick={(e) => e.stopPropagation()}>
          <Tooltip label={m.can_manage ? "Collect now" : `Only ${m.owner} or an administrator can collect this monitor`}>
            <Button size="sm" variant="ghost" icon={<Activity />} loading={busy === m.id} disabled={!m.can_manage} onClick={() => collect(m)} aria-label={`Collect ${m.table} now`} />
          </Tooltip>
          <Menu align="end" trigger={<Button size="sm" variant="ghost" icon={<MoreHorizontal />} aria-label={`Actions for ${m.table}`} />}
            items={[
              { label: "Edit", icon: <Pencil />, disabled: !m.can_manage, onSelect: () => onEdit(m) },
              { type: "separator" },
              { label: "Delete monitor", icon: <Trash2 />, danger: true, disabled: !m.can_manage, onSelect: () => setDeleting(m) },
            ]} />
        </span>
      ),
    },
  ];

  return (
    <>
      <Table columns={columns} rows={monitors} rowKey={(m) => String(m.id)} loading={loading} error={error} selectedKey={selectedId === null ? null : String(selectedId)} onRowClick={onSelect} />
      {deleting && (
        <Dialog title="Delete monitor" onClose={() => setDeleting(null)} description={<span className="mono">{deleting.table}</span>}
          footer={<><Button onClick={() => setDeleting(null)}>Cancel</Button><Button variant="danger" loading={busy === deleting.id} onClick={() => remove(deleting)}>Delete monitor</Button></>}>
          <p>This removes the monitor, its metric history and its anomalies. The table is not touched.</p>
        </Dialog>
      )}
    </>
  );
}
