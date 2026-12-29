// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Activity, Bug, Gauge, RefreshCw, TriangleAlert, Users } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useMemo, useState, type ReactNode } from "react";
import { VizChart, useChartEnv, type CartesianSpec } from "@/components/charts";
import { fmtBytes, useFetch } from "@/components/admin/ui";
import { Badge, IconButton, IconTile, Select, Skeleton, Table, cx, type Column, type Hue } from "@/components/shell";
import { Card, fmtClock, fmtMs, fmtPercent } from "@/components/ops/dashboard/ui";
import type { Environments } from "@/components/ops/dashboard/types";
import { issueHref, useDx } from "./api";
import type { Issue, Overview, OverviewRange, SlowRoute } from "./types";
import { LoadError, Sparkline, StatusBadge, TypeBadge } from "./ui";

const RANGES = [{ value: "24h", label: "Last 24 hours" }, { value: "7d", label: "Last 7 days" }, { value: "30d", label: "Last 30 days" }];
const POLL_MS = 30_000;

function Kpi({ label, value, hint, icon, hue, tone }: { label: string; value: ReactNode; hint?: string; icon: ReactNode; hue: Hue; tone?: "warn" | "err" }) {
  return (
    <div className="flex min-w-0 items-start gap-3 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-3.5 py-3 shadow-[var(--shadow-card)]">
      <IconTile icon={icon} hue={hue} size="md" />
      <div className="min-w-0 flex-1">
        <div className="truncate text-[12px] leading-4 text-[var(--muted)]" title={label}>{label}</div>
        <div className={cx("mt-0.5 truncate text-[22px] font-semibold leading-7 tracking-[-0.02em] tabular-nums", tone === "err" && "text-[var(--err)]", tone === "warn" && "text-[var(--warn)]")}>{value}</div>
        <div className="mt-0.5 truncate text-[12px] leading-4 text-[var(--muted)]" title={hint}>{hint ?? "\u00a0"}</div>
      </div>
    </div>
  );
}

function Kpis({ data }: { data: Overview | null }) {
  const grid = "grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6";
  if (!data) return <div className={grid} role="status" aria-label="Loading key figures">{Array.from({ length: 6 }, (_, i) => <Skeleton key={i} className="h-[92px] rounded-lg" />)}</div>;
  const t = data.totals;
  const quiet = t.requests === 0;
  return (
    <div className={grid}>
      <Kpi icon={<Activity />} hue="blue" label="Requests" value={t.requests.toLocaleString()} hint={`${t.events.toLocaleString()} error events`} />
      <Kpi icon={<TriangleAlert />} hue="emerald" label="5xx error rate" value={quiet ? "n/a" : fmtPercent(t.error_rate)} hint={`${t.errors_5xx.toLocaleString()} server errors`}
        tone={quiet ? undefined : t.error_rate >= 0.05 ? "err" : t.error_rate > 0 ? "warn" : undefined} />
      <Kpi icon={<Bug />} hue="violet" label="New issues" value={t.new_issues.toLocaleString()} hint="First seen in range" />
      <Kpi icon={<RefreshCw />} hue="rose" label="Regressed issues" value={t.regressed_issues.toLocaleString()} hint="Came back after a fix" tone={t.regressed_issues > 0 ? "err" : undefined} />
      <Kpi icon={<Users />} hue="cyan" label="Affected users" value={t.affected_users.toLocaleString()} hint="Hit at least one error" />
      <Kpi icon={<Gauge />} hue="amber" label="Open issues" value={t.open_issues.toLocaleString()} hint="Not resolved or ignored" />
    </div>
  );
}

function ErrorChart({ data }: { data: Overview | null }) {
  const palette = useChartEnv()?.palette;
  const spec = useMemo<CartesianSpec | null>(() => {
    if (!data || data.series.length === 0) return null;
    const [blue, amber, violet, , rose] = palette ?? [];
    const at = (p: Overview["series"][number]) => new Date(p.ts).getTime();
    const bars = (name: string, pick: (p: Overview["series"][number]) => number, color: string | undefined) =>
      ({ name, kind: "bar" as const, color, points: data.series.map((p) => [at(p), pick(p)] as [number, number]) });
    const long = data.range !== "24h";
    return {
      type: "cartesian", xKind: "time", stack: "stacked", legend: "bottom", smooth: false,
      x: { format: (t: number) => (long ? new Date(t).toLocaleDateString([], { month: "short", day: "numeric" }) : fmtClock(t, false)) },
      tipTitle: (t: number) => new Date(t).toLocaleString(),
      y: { title: "Error events", min: 0, integer: true },
      yRight: { title: "5xx responses", min: 0, integer: true },
      series: [
        bars("Browser", (p) => p.events_client, blue),
        bars("API", (p) => p.events_server, violet),
        bars("Background", (p) => p.events_background, amber),
        { name: "5xx responses", kind: "line", color: rose, axis: "right", unstacked: true, symbols: "never", width: 1.75, points: data.series.map((p) => [at(p), p.errors_5xx] as [number, number]) },
      ],
    };
  }, [data, palette]);
  return <div className="h-[260px]"><VizChart spec={spec} loading={!data} ariaLabel="Error events by type and 5xx responses over time" empty="No errors or requests recorded in this range." /></div>;
}

function HealthStrip({ data }: { data: Overview | null }) {
  if (!data) return <Skeleton className="h-16 rounded-lg" />;
  const h = data.health;
  const used = h.cap_bytes > 0 ? h.db_bytes / h.cap_bytes : 0;
  const full = used >= 0.9 ? "err" : used >= 0.75 ? "warn" : "ok";
  return (
    <div className="grid gap-3 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-4 py-3 text-[13px] sm:grid-cols-2 lg:grid-cols-4" role="group" aria-label="Capture pipeline health">
      <div><div className="text-[12px] text-[var(--muted)]">Writer</div><Badge tone={h.writer_alive ? "ok" : "err"} dot>{h.writer_alive ? "Running" : "Stopped"}</Badge></div>
      <div><div className="text-[12px] text-[var(--muted)]">Queue depth</div><span className="tnum font-medium">{h.queue_depth.toLocaleString()}</span></div>
      <div><div className="text-[12px] text-[var(--muted)]">Dropped since start</div><span className={cx("tnum font-medium", h.dropped_total > 0 && "text-[var(--warn)]")}>{h.dropped_total.toLocaleString()}</span></div>
      <div>
        <div className="text-[12px] text-[var(--muted)]">Database {fmtBytes(h.db_bytes)} of {fmtBytes(h.cap_bytes)}</div>
        <div role="progressbar" aria-label="Diagnostics database size against its cap" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(Math.min(1, used) * 100)} className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-[var(--surface-3)]">
          <div className={cx("h-full rounded-full", full === "err" ? "bg-[var(--err)]" : full === "warn" ? "bg-[var(--warn)]" : "bg-[var(--ok)]")} style={{ width: `${Math.min(100, used * 100)}%` }} />
        </div>
      </div>
    </div>
  );
}

export function OverviewTab() {
  const router = useRouter();
  const [range, setRange] = useState<OverviewRange>("24h");
  const [env, setEnv] = useState("");
  const envs = useFetch<Environments>("/api/environments");
  const path = `/overview?range=${range}${env ? `&environment=${encodeURIComponent(env)}` : ""}`;
  const overview = useDx<Overview>(path, POLL_MS);
  const { data, error } = overview;

  const issueCols: Column<Issue>[] = [
    { key: "title", header: "Issue", cell: (i) => <Link href={issueHref(i.id)} className="text-[var(--link)] hover:underline" title={i.title}><span className="mono mr-1.5 text-[12px] text-[var(--muted)]">{i.short_id}</span>{i.title}</Link> },
    { key: "type", header: "Type", width: "96px", cell: (i) => <TypeBadge type={i.type} /> },
    { key: "status", header: "Status", width: "120px", cell: (i) => <StatusBadge status={i.status} /> },
    { key: "count", header: "Events", width: "80px", align: "right", cell: (i) => <span className="tnum">{i.count.toLocaleString()}</span> },
    { key: "users", header: "Users", width: "70px", align: "right", cell: (i) => <span className="tnum">{i.users.toLocaleString()}</span> },
    { key: "trend", header: "24 h", width: "112px", cell: (i) => <Sparkline values={i.trend} /> },
  ];
  const routeCols: Column<SlowRoute>[] = [
    { key: "route", header: "Route", cell: (r) => <span title={`${r.method} ${r.route}`}><span className="mono mr-1.5 text-[12px] text-[var(--muted)]">{r.method}</span>{r.route}</span> },
    { key: "count", header: "Calls", width: "80px", align: "right", cell: (r) => <span className="tnum">{r.count.toLocaleString()}</span> },
    { key: "avg", header: "Avg", width: "80px", align: "right", cell: (r) => <span className="tnum">{fmtMs(r.avg_ms)}</span> },
    { key: "p95", header: "p95", width: "80px", align: "right", cell: (r) => <span className="tnum">{fmtMs(r.p95_ms)}</span> },
    { key: "max", header: "Max", width: "80px", align: "right", cell: (r) => <span className="tnum">{fmtMs(r.max_ms)}</span> },
    { key: "errors", header: "5xx", width: "64px", align: "right", cell: (r) => <span className={cx("tnum", r.errors > 0 && "text-[var(--err)]")}>{r.errors.toLocaleString()}</span> },
  ];
  const envOptions = [{ value: "", label: "All environments" }, ...(envs.data?.items ?? []).map((e) => ({ value: e.slug, label: e.name }))];

  if (!data && error) return <LoadError error={error} onRetry={overview.refresh} what="the overview" />;
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <Select aria-label="Time range" value={range} onChange={(v) => setRange(v as OverviewRange)} options={RANGES} />
        <Select aria-label="Environment" value={env} onChange={setEnv} options={envOptions} />
        <span className="ml-auto flex items-center gap-2 text-[12px] text-[var(--muted)]" role="status">
          {error && data && <span className="text-[var(--warn)]">Last update failed, retrying</span>}
          {overview.updatedAt !== null && <span>Updated {fmtClock(overview.updatedAt)}</span>}
          <IconButton label="Refresh now" icon={<RefreshCw className={overview.fetching ? "animate-spin" : undefined} />} onClick={overview.refresh} />
        </span>
      </div>
      <Kpis data={data} />
      <Card title="Errors over time" note="Error events by where they happened, with the 5xx responses the API sent.">
        <ErrorChart data={data} />
      </Card>
      <HealthStrip data={data} />
      <div className="grid gap-4 xl:grid-cols-2">
        <Card title="Top issues" note="Most frequent in this range.">
          <Table columns={issueCols} rows={data?.top_issues ?? []} rowKey={(i) => String(i.id)} loading={!data} onRowClick={(i) => router.push(issueHref(i.id))} minWidth={560}
            empty={<p className="px-3 py-6 text-center text-[var(--muted)]">No issues in this range.</p>} />
        </Card>
        <Card title="Slowest routes" note="By 95th percentile latency.">
          <Table columns={routeCols} rows={data?.slowest_routes ?? []} rowKey={(r) => `${r.method} ${r.route}`} loading={!data} minWidth={520}
            empty={<p className="px-3 py-6 text-center text-[var(--muted)]">No requests recorded in this range.</p>} />
        </Card>
      </div>
    </div>
  );
}
