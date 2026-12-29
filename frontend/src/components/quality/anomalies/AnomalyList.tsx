// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type ReactNode } from "react";
import { Bell, BellOff, CheckCheck, LineChart, MoreHorizontal } from "lucide-react";
import { useHasPermission } from "@/components/auth/session";
import { Badge, Button, Menu, Table, Tooltip, toast, type Column } from "@/components/shell";
import { fmtAgo } from "@/components/jobs/ui";
import { StatusBadge, send, when } from "../shared";
import { MuteDialog } from "./MuteDialog";
import { SEVERITY_TONE, formatValue, type Anomaly, type Monitor } from "./types";

/** Anomalies with their state and the actions that move them: acknowledge, mute, unmute, show the timeline. */
export function AnomalyList({ anomalies, monitors, loading, error, onShow, onChanged }:
  { anomalies: Anomaly[]; monitors: Monitor[]; loading: boolean; error: ReactNode; onShow: (a: Anomaly) => void; onChanged: () => void }) {
  const [muting, setMuting] = useState<Anomaly | null>(null);
  const canWrite = useHasPermission("catalog.write"); // acknowledging and muting change the monitor; the server answers 403 otherwise

  const acknowledge = async (a: Anomaly) => {
    try { await send("POST", `/api/anomalies/${a.id}/acknowledge`, {}); toast.success("Anomaly acknowledged"); } catch { /* shown by api() */ } finally { onChanged(); }
  };
  const unmute = async (a: Anomaly) => {
    try { await send("DELETE", `/api/anomalies/monitors/${a.monitor_id}/mute?metric=${encodeURIComponent(a.metric)}`); toast.success(`${a.label} unmuted`); } catch { /* shown by api() */ } finally { onChanged(); }
  };

  const columns: Column<Anomaly>[] = [
    { key: "severity", header: "Severity", width: "10%", cell: (a) => <Badge tone={SEVERITY_TONE[a.severity]}>{a.severity}</Badge> },
    { key: "metric", header: "Table and metric", width: "30%", cell: (a) => <><div className="truncate">{a.label}</div><div className="mono truncate text-[12px] text-[var(--muted)]">{a.fqn}</div></> },
    {
      key: "status", header: "Status", width: "14%", className: "whitespace-normal",
      cell: (a) => <><StatusBadge status={a.status} />{a.status === "acknowledged" && a.acknowledged_by && <div className="mt-0.5 text-[12px] text-[var(--muted)]">by {a.acknowledged_by}</div>}{a.status === "resolved" && a.resolved_reason && <div className="mt-0.5 line-clamp-2 text-[12px] text-[var(--muted)]">{a.resolved_reason}</div>}</>,
    },
    {
      key: "values", header: "Observed (expected)", width: "17%",
      cell: (a) => a.values_hidden
        ? <Tooltip label="A data policy applies to you on this table, so values are not shown."><span className="text-[var(--muted)]">Hidden by policy</span></Tooltip>
        : <>{formatValue(a.observed, a.unit)} <span className="text-[var(--muted)]">({formatValue(a.expected, a.unit)})</span></>,
    },
    { key: "first", header: "Detected", width: "13%", cell: (a) => <Tooltip label={when(a.first_ts)}><span>{fmtAgo(a.first_ts)}</span></Tooltip> },
    { key: "points", header: "Points", width: "8%", cell: (a) => a.points },
    {
      key: "actions", header: "", width: "8%", align: "right",
      cell: (a) => (
        <span onClick={(e) => e.stopPropagation()}>
          <Menu align="end" trigger={<Button size="sm" variant="ghost" icon={<MoreHorizontal />} aria-label={`Actions for ${a.label} anomaly`} />}
            items={[
              { label: "Show timeline", icon: <LineChart />, onSelect: () => onShow(a) },
              ...(canWrite ? [
                { label: "Acknowledge", icon: <CheckCheck />, disabled: a.status !== "open" && a.status !== "muted", onSelect: () => acknowledge(a) },
                ...(a.status === "muted"
                  ? [{ label: "Unmute metric", icon: <Bell />, onSelect: () => unmute(a) }]
                  : [{ label: "Mute metric...", icon: <BellOff />, disabled: !monitors.some((m) => m.id === a.monitor_id && m.metrics.includes(a.metric)), onSelect: () => setMuting(a) }]),
              ] : []),
            ]} />
        </span>
      ),
    },
  ];

  return (
    <>
      <Table columns={columns} rows={anomalies} rowKey={(a) => String(a.id)} loading={loading} error={error} onRowClick={onShow} />
      {muting && <MuteDialog monitorId={muting.monitor_id} metric={muting.metric} metricLabel={muting.label} table={muting.fqn} onClose={() => setMuting(null)} onDone={() => { setMuting(null); onChanged(); }} />}
    </>
  );
}
