// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Activity, Clock3, Gauge, Hourglass, Lock, MemoryStick, Timer, TriangleAlert } from "lucide-react";
import type { ReactNode } from "react";
import { IconTile, Skeleton, cx, type Hue } from "@/components/shell";
import type { Overview } from "./types";
import { NO_DATA, fmtMs, fmtPercent, fmtUptime } from "./ui";

type Tone = "ok" | "warn" | "err" | undefined;
const TONE: Record<"ok" | "warn" | "err", string> = { ok: "text-[var(--ok)]", warn: "text-[var(--warn)]", err: "text-[var(--err)]" };
const TONE_HUE: Record<"ok" | "warn" | "err", Hue> = { ok: "emerald", warn: "amber", err: "rose" };

/** One figure. The tile keeps a fixed height and the value a tabular face, so numbers that change on every poll never move the layout. */
function Kpi({ label, value, hint, tone, icon, hue }: { label: string; value: ReactNode; hint?: string; tone?: Tone; icon: ReactNode; hue: Hue }) {
  return (
    <div className="flex min-w-0 items-start gap-3 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-3.5 py-3 shadow-[var(--shadow-card)]">
      <IconTile icon={icon} hue={tone ? TONE_HUE[tone] : hue} size="md" />
      <div className="min-w-0 flex-1">
        <div className="truncate text-[12px] leading-4 text-[var(--muted)]" title={label}>{label}</div>
        <div className={cx("mt-0.5 truncate text-[22px] font-semibold leading-7 tracking-[-0.02em] tabular-nums", tone && TONE[tone])}>{value}</div>
        <div className="mt-0.5 truncate text-[12px] leading-4 text-[var(--muted)]" title={hint}>{hint ?? "\u00a0"}</div>
      </div>
    </div>
  );
}

export function KpiRow({ data }: { data: Overview | null }) {
  const grid = "grid grid-cols-2 gap-3 md:grid-cols-4";
  if (!data) {
    return (
      <div className={grid} role="status" aria-label="Loading key figures">
        {Array.from({ length: 8 }, (_, i) => <Skeleton key={i} className="h-[92px] rounded-lg" />)}
      </div>
    );
  }
  const { requests: r, queues: q, duckdb: d } = data;
  const depth = q.jobs_queued + q.jobs_running + q.queries_running;
  const quiet = r.total === 0;
  const errTone: Tone = quiet ? undefined : r.error_rate >= 0.05 ? "err" : r.error_rate > 0 ? "warn" : "ok";
  const lock = d.lock_wait_p95_ms;
  return (
    <div className={grid}>
      <Kpi icon={<Activity />} hue="blue" label="Requests per second" value={r.rps.toLocaleString(undefined, { maximumFractionDigits: 1 })} hint={`${r.total.toLocaleString()} in 5 min`} />
      <Kpi icon={<TriangleAlert />} hue="emerald" label="Error rate, 5 min" value={quiet ? NO_DATA : fmtPercent(r.error_rate)} hint={`${r.errors.toLocaleString()} server errors`} tone={errTone} />
      <Kpi icon={<Timer />} hue="cyan" label="Latency p50" value={fmtMs(r.p50_ms)} hint="Median request" />
      <Kpi icon={<Gauge />} hue="violet" label="Latency p95" value={fmtMs(r.p95_ms)} hint="Slowest 5 percent" tone={r.p95_ms !== null && r.p95_ms >= 5000 ? "warn" : undefined} />
      <Kpi icon={<Hourglass />} hue="amber" label="Queue depth" value={depth.toLocaleString()} hint={`${q.jobs_queued} queued, ${q.jobs_running + q.queries_running} running`} />
      <Kpi icon={<Lock />} hue="rose" label="DuckDB lock wait p95" value={fmtMs(lock)} hint={`${d.waits_5m.toLocaleString()} waits in 5 min`} tone={d.timeouts_total > 0 ? "warn" : undefined} />
      <Kpi icon={<Clock3 />} hue="emerald" label="Uptime" value={fmtUptime(data.uptime_seconds)} hint={`${data.process.threads} threads`} />
      <Kpi icon={<MemoryStick />} hue="violet" label="Peak memory" value={`${Math.round(data.process.peak_rss_mb).toLocaleString()} MB`} hint={`${Math.round(data.process.cpu_seconds).toLocaleString()} s of CPU time`} />
    </div>
  );
}
