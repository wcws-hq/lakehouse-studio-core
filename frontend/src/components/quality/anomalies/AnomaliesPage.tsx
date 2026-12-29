// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { BellOff, Plus, Radar, Siren, TriangleAlert } from "lucide-react";
import { READ_ONLY_REASON, useHasPermission } from "@/components/auth/session";
import { Button, EmptyState, Select, Tabs } from "@/components/shell";
import { Card, LoadError, Stat, StatRow, StatRowSkeleton, TablePicker, useFetch } from "../shared";
import { AnomalyList } from "./AnomalyList";
import { MonitorDialog } from "./MonitorDialog";
import { MonitorsTable } from "./MonitorsTable";
import { SeriesPanel } from "./SeriesPanel";
import { SEVERITY_ORDER, type Anomaly, type Monitor } from "./types";

const STATES = [{ value: "active", label: "Active" }, { value: "resolved", label: "Resolved" }, { value: "all", label: "All" }];
const SEVERITIES = [{ value: "", label: "Any severity" }, { value: "critical", label: "Critical" }, { value: "high", label: "High" }, { value: "medium", label: "Medium" }, { value: "low", label: "Low" }];
const REFRESH_MS = 30_000;

/** /quality/anomalies: monitors, the metric timeline of the selected one, and the anomaly list. `?table=` filters everything to one table. */
export default function AnomaliesPage() {
  const router = useRouter();
  const canWrite = useHasPermission("catalog.write"); // creating a monitor needs it; the server answers 403 otherwise
  const table = useSearchParams().get("table") ?? "";
  const q = encodeURIComponent(table);
  const [state, setState] = useState("active");
  const [severity, setSeverity] = useState("");
  const [focus, setFocus] = useState<{ monitorId: number; metric: string | null } | null>(null);
  const [dialog, setDialog] = useState<{ monitor?: Monitor } | null>(null);

  const monitors = useFetch<Monitor[]>(`/api/anomalies/monitors${table ? `?table=${q}` : ""}`, REFRESH_MS);
  const anomalies = useFetch<Anomaly[]>(`/api/anomalies?limit=200${table ? `&table=${q}` : ""}${state === "all" ? "" : `&status=${state}`}${severity ? `&severity=${severity}` : ""}`, REFRESH_MS);

  const reload = () => { monitors.reload(); anomalies.reload(); };
  const setTable = (t: string) => router.replace(t ? `/quality/anomalies?table=${encodeURIComponent(t)}` : "/quality/anomalies");

  const list = monitors.data ?? [];
  const selected = list.find((m) => m.id === focus?.monitorId) ?? list[0] ?? null;
  const metric = selected && focus?.metric && selected.metrics.includes(focus.metric) ? focus.metric : selected?.metrics[0] ?? null;
  const show = (a: Anomaly) => setFocus({ monitorId: a.monitor_id, metric: a.metric });
  // the timeline refetches whenever what it shows changed: a collection ran, a mute changed, an anomaly moved
  const version = selected ? [selected.last_run_at, selected.mutes.length, ...Object.values(selected.open),
    ...(anomalies.data ?? []).filter((a) => a.monitor_id === selected.id).map((a) => `${a.id}${a.status}${a.points}`)].join("-") : "";

  const openCount = list.reduce((n, m) => n + SEVERITY_ORDER.reduce((k, s) => k + (m.open[s] ?? 0), 0), 0);
  const severeCount = list.reduce((n, m) => n + (m.open.critical ?? 0) + (m.open.high ?? 0), 0);
  const mutedCount = list.reduce((n, m) => n + m.mutes.length, 0);

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-3">
        <TablePicker value={table} onChange={setTable} allowAll />
        <Button variant="primary" icon={<Plus />} className="ml-auto" disabled={!canWrite} title={canWrite ? undefined : READ_ONLY_REASON} onClick={() => setDialog({})}>New monitor</Button>
      </div>

      {monitors.data ? list.length > 0 && (
        <StatRow>
          <Stat label="Monitors" value={list.length} icon={<Radar />} hue="cyan" />
          <Stat label="Open anomalies" value={openCount} icon={<Siren />} hue="amber" tone="warn" />
          <Stat label="Critical or high" value={severeCount} icon={<TriangleAlert />} hue="rose" tone="err" />
          <Stat label="Muted metrics" value={mutedCount} icon={<BellOff />} hue="violet" />
        </StatRow>
      ) : !monitors.error && <StatRowSkeleton />}

      <Card title="Monitors" hint="Select a monitor to chart one of its metrics below." icon={<Radar />} hue="cyan" flush>
        {monitors.data && list.length === 0 ? (
          <EmptyState compact art="chart" title={table ? "This table has no monitor" : "No anomaly monitors yet"}
            description="A monitor collects row count, null rates, freshness and more on a schedule and flags values that break the usual pattern."
            action={<Button variant="primary" icon={<Plus />} disabled={!canWrite} title={canWrite ? undefined : READ_ONLY_REASON} onClick={() => setDialog({})}>New monitor</Button>} />
        ) : (
          <MonitorsTable monitors={list} selectedId={selected?.id ?? null} loading={!monitors.data && !monitors.error} error={monitors.error ? <LoadError message={monitors.error} onRetry={monitors.reload} /> : null}
            onSelect={(m) => setFocus({ monitorId: m.id, metric: null })} onEdit={(m) => setDialog({ monitor: m })} onChanged={reload} />
        )}
      </Card>

      {selected && metric && (
        <SeriesPanel key={`series-${selected.id}`} monitor={selected} metric={metric} version={version}
          onMetric={(m) => setFocus({ monitorId: selected.id, metric: m })} onChanged={reload} />
      )}

      <Card title="Anomalies" icon={<Siren />} hue="amber" hint="Values that broke the usual pattern of their metric."
        actions={<><Tabs tabs={STATES} value={state} onChange={setState} className="border-b-0" /><Select value={severity} onChange={setSeverity} options={SEVERITIES} className="w-[160px]" aria-label="Severity" /></>} flush>
        {anomalies.data && anomalies.data.length === 0 ? (
          <EmptyState compact art="search" title={state === "active" ? "No active anomalies" : "No anomalies"} description="Values are within their usual range, or a monitor has not collected enough history to judge them yet." />
        ) : (
          <AnomalyList anomalies={anomalies.data ?? []} monitors={list} loading={!anomalies.data && !anomalies.error} error={anomalies.error ? <LoadError message={anomalies.error} onRetry={anomalies.reload} /> : null} onShow={show} onChanged={reload} />
        )}
      </Card>

      {dialog && (
        <MonitorDialog key={`dialog-${dialog.monitor?.id ?? "new"}`} monitor={dialog.monitor} initialTable={table} onClose={() => setDialog(null)}
          onSaved={() => { setDialog(null); reload(); }} />
      )}
    </div>
  );
}
