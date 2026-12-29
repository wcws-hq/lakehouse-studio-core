// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { BellOff, Bell, ChartLine } from "lucide-react";
import { READ_ONLY_REASON, useHasPermission } from "@/components/auth/session";
import { Badge, Button, Select, Skeleton, toast } from "@/components/shell";
import { Card, Notice, TrendChart, send, useFetch, when, type TrendSeries } from "../shared";
import { MuteDialog } from "./MuteDialog";
import { SEVERITY_TONE, formatValue, type Monitor, type Series } from "./types";

const DAYS = [{ value: "1", label: "Last day" }, { value: "7", label: "Last 7 days" }, { value: "30", label: "Last 30 days" }, { value: "90", label: "Last 90 days" }];

/** Timeline of one metric: the values, the expected band, and a marker on every flagged point. */
export function SeriesPanel({ monitor, metric, onMetric, version, onChanged }:
  { monitor: Monitor; metric: string; onMetric: (m: string) => void; version: string; onChanged: () => void }) {
  const [days, setDays] = useState("7");
  const [muting, setMuting] = useState(false);
  const [unmuting, setUnmuting] = useState(false);
  const canWrite = useHasPermission("catalog.write"); // muting changes the monitor; the server answers 403 otherwise
  const series = useFetch<Series>(`/api/anomalies/monitors/${monitor.id}/series?metric=${encodeURIComponent(metric)}&days=${days}&v=${version}`);
  const data = series.data?.metric === metric && series.data.monitor_id === monitor.id ? series.data : null;
  const unit = data?.unit ?? monitor.metric_labels[metric]?.unit ?? "value";
  const hidden = data?.values_hidden ?? false;
  const format = useMemo(() => (hidden ? (v: number) => v.toFixed(2) : (v: number) => formatValue(v, unit)), [hidden, unit]);
  const mute = monitor.mutes.find((m) => m.metric === metric);
  const label = monitor.metric_labels[metric]?.label ?? metric;

  const chart = useMemo<TrendSeries[]>(() => {
    if (!data) return [];
    const y = (p: Series["points"][number]) => (hidden ? p.score : p.value);
    const line: [number, number | null][] = data.points.filter((p) => y(p) !== null).map((p) => [p.ts, y(p)]);
    const flagged: [number, number | null][] = data.points.filter((p) => p.flagged && y(p) !== null).map((p) => [p.ts, y(p)]);
    const upper: [number, number | null][] = data.points.filter((p) => p.upper !== null).map((p) => [p.ts, p.upper]);
    const lower: [number, number | null][] = data.points.filter((p) => p.lower !== null).map((p) => [p.ts, p.lower]);
    return [
      { name: hidden ? "Anomaly score" : label, points: line, tone: "accent" },
      ...(upper.length ? [{ name: "Upper bound", points: upper, tone: "ok" as const, dashed: true }, { name: "Lower bound", points: lower, tone: "ok" as const, dashed: true }] : []),
      ...(flagged.length ? [{ name: "Anomaly", points: flagged, kind: "scatter" as const, tone: "err" as const }] : []),
    ];
  }, [data, hidden, label]);

  const unmute = async () => {
    setUnmuting(true);
    try {
      await send("DELETE", `/api/anomalies/monitors/${monitor.id}/mute?metric=${encodeURIComponent(metric)}`);
      toast.success(`${label} unmuted`);
      onChanged();
    } catch { /* api() already showed the server's message */ } finally { setUnmuting(false); }
  };

  return (
    <Card title={<span className="mono">{monitor.table}</span>} hint="Timeline of one metric: its values, the expected band and every flagged point." icon={<ChartLine />} hue="blue"
      actions={<>
        <Select value={metric} onChange={onMetric} className="min-w-[220px]" aria-label="Metric"
          options={monitor.metrics.map((k) => ({ value: k, label: monitor.metric_labels[k]?.label ?? k }))} />
        <Select value={days} onChange={setDays} options={DAYS} className="w-[150px]" aria-label="Range" />
        {mute ? (
          <>
            <Badge tone="neutral" icon={<BellOff />}>{mute.until_ms ? `Muted until ${when(mute.until_ms)}` : "Muted until unmuted"}</Badge>
            <Button size="sm" icon={<Bell />} loading={unmuting} disabled={!canWrite} title={canWrite ? undefined : READ_ONLY_REASON} onClick={unmute}>Unmute</Button>
          </>
        ) : <Button size="sm" icon={<BellOff />} disabled={!canWrite} title={canWrite ? undefined : READ_ONLY_REASON} onClick={() => setMuting(true)}>Mute metric</Button>}
      </>}>
      {mute?.note && <div className="mb-2 text-[12px] text-[var(--muted)]">Note from {mute.muted_by}: {mute.note}</div>}
      {series.error ? <Notice tone="err">{series.error}</Notice> : !data ? <Skeleton className="h-[260px] w-full" /> : (
        <>
          <TrendChart series={chart} height={260} format={format} ariaLabel={`Timeline of ${label}`}
            empty={`No points in this range yet. Use Collect now to add one; scoring starts after ${data.min_history} points.`} />
          <div className="mt-2 flex flex-wrap items-center gap-2 text-[12px] text-[var(--muted)]">
            <span>{data.points.length} {data.points.length === 1 ? "point" : "points"} in range</span>
            {data.anomalies.slice(0, 3).map((a) => (
              <Badge key={a.id} tone={SEVERITY_TONE[a.severity]}>{a.severity} {a.status}, {when(a.first_ts)}</Badge>
            ))}
            {hidden && <span>A data policy applies to you on this table, so the chart shows the anomaly score instead of the values.</span>}
          </div>
        </>
      )}
      {muting && <MuteDialog monitorId={monitor.id} metric={metric} metricLabel={label} table={monitor.table} onClose={() => setMuting(false)} onDone={() => { setMuting(false); onChanged(); }} />}
    </Card>
  );
}
