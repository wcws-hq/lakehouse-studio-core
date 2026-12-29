// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Clock, Download, Sparkles, Terminal } from "lucide-react";
import { useMemo, type ReactNode } from "react";
import { ErrorBanner, fmtTime, useFetch } from "@/components/admin/ui";
import { Badge, IconTile, Skeleton, type Hue } from "@/components/shell";
import { VizChart, type CartesianSpec } from "@/components/charts";
import UsageBar, { UsageSkeleton } from "./UsageBar";
import { fmtAmount, fmtReset, type KindInfo, type SeriesDay, type UsageData } from "./types";

const TOP_METRICS: { metric: string; title: string; icon: ReactNode; hue: Hue; format: (n: number) => string }[] = [
  { metric: "sql_seconds", title: "SQL run time", icon: <Clock />, hue: "cyan", format: (n) => fmtAmount("seconds", n) },
  { metric: "queries", title: "Queries", icon: <Terminal />, hue: "blue", format: (n) => Math.round(n).toLocaleString() },
  { metric: "export_rows", title: "Exported rows", icon: <Download />, hue: "emerald", format: (n) => Math.round(n).toLocaleString() },
  { metric: "ai_tokens", title: "AI tokens", icon: <Sparkles />, hue: "violet", format: (n) => Math.round(n).toLocaleString() },
];

function Card({ title, note, children }: { title: string; note?: string; children: ReactNode }) {
  return (
    <section aria-label={title} className="min-w-0 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4">
      <h3 className="font-semibold">{title}</h3>
      {note && <p className="text-[12px] text-[var(--muted)]">{note}</p>}
      <div className="mt-3 h-[220px]">{children}</div>
    </section>
  );
}

function SectionTitle({ children, aside }: { children: ReactNode; aside?: ReactNode }) {
  return (
    <div className="mb-3 flex flex-wrap items-baseline gap-x-3 gap-y-1">
      <h3 className="text-[16px] font-semibold leading-6 tracking-[-0.01em]">{children}</h3>
      {aside}
    </div>
  );
}

function perDay(series: SeriesDay[], name: string, pick: (d: SeriesDay) => number | null, format: (v: number) => string, kind: "bar" | "line" = "bar", yTitle?: string): CartesianSpec {
  return {
    type: "cartesian", stack: "none", legend: "hidden", categories: series.map((d) => d.day.slice(5)), connectNulls: true,
    y: { title: yTitle, min: 0, format }, series: [{ name, kind, values: series.map(pick), format }],
  };
}

export default function OverviewTab({ kinds }: { kinds: KindInfo[] }) {
  const usage = useFetch<UsageData>("/api/quotas/usage?days=30", 30000);
  const data = usage.data;

  const charts = useMemo(() => {
    if (!data) return null;
    const s = data.series;
    const count = (v: number) => Math.round(v).toLocaleString();
    const tokensAndSpend: CartesianSpec = {
      type: "cartesian", stack: "none", legend: "bottom", categories: s.map((d) => d.day.slice(5)),
      y: { title: "Tokens", min: 0, format: count }, yRight: { title: "USD", min: 0, format: (v) => fmtAmount("usd", v) },
      series: [
        { name: "Tokens", kind: "bar", values: s.map((d) => d.ai_tokens), format: count },
        { name: "Spend", kind: "line", axis: "right", values: s.map((d) => d.ai_spend), format: (v) => fmtAmount("usd", v) },
      ],
    };
    const queries: CartesianSpec = {
      type: "cartesian", stack: "none", legend: "bottom", categories: s.map((d) => d.day.slice(5)), y: { title: "Statements", min: 0, format: count },
      series: [
        { name: "Queries", kind: "bar", values: s.map((d) => d.queries), format: count },
        { name: "Refused by a quota", kind: "line", values: s.map((d) => d.refused), format: count },
      ],
    };
    return {
      sql: perDay(s, "SQL run time", (d) => d.sql_seconds, (v) => fmtAmount("seconds", v)),
      queries,
      exports: perDay(s, "Exported rows", (d) => d.export_rows, count),
      ai: tokensAndSpend,
      serverless: perDay(s, "Serverless spend", (d) => d.serverless_spend, (v) => fmtAmount("usd", v)),
      storage: perDay(s, "Storage", (d) => d.storage_bytes, (v) => fmtAmount("bytes", v), "line"),
    };
  }, [data]);

  if (usage.error) return <ErrorBanner>{usage.error}</ErrorBanner>;
  if (!data || !charts) {
    return (
      <div className="grid gap-8">
        <UsageSkeleton label="Loading usage" />
        <div className="grid gap-4 lg:grid-cols-2">
          {Array.from({ length: 4 }, (_, i) => <Skeleton key={i} className="h-[274px] rounded-xl" />)}
        </div>
      </div>
    );
  }

  const bars = kinds.map((k) => {
    const row = data.summary.workspace[k.id];
    const used = k.id === "storage_bytes" && data.storage.bytes === null ? null : row?.used ?? 0;
    return { k, used, limit: row?.limit ?? null };
  });
  const refused = data.summary.refused_today;

  return (
    <div className="grid gap-8">
      <section aria-label="Today">
        <SectionTitle aside={<span className="text-[var(--muted)]">UTC day {data.summary.day}. Daily limits reset in {fmtReset(data.summary.resets_at)}.</span>}>Today, whole workspace</SectionTitle>
        <div className="grid gap-x-8 gap-y-5 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-5 md:grid-cols-2">
          {bars.map(({ k, used, limit }) => (
            <UsageBar key={k.id} label={k.label} unit={k.unit} used={used} limit={limit}
              note={k.id === "storage_bytes" && data.storage.measured_at ? `Measured ${fmtTime(data.storage.measured_at)}. Warehouse file ${fmtAmount("bytes", data.storage.duckdb_bytes)}.` : undefined} />
          ))}
        </div>
        <p className="mt-3 flex flex-wrap items-center gap-2 text-[var(--muted)]">
          <Badge tone={refused === 0 ? "ok" : "warn"} dot>{refused === 0 ? "No request was refused by a quota today" : `${refused.toLocaleString()} ${refused === 1 ? "request was" : "requests were"} refused by a quota today`}</Badge>
          Per-person limits are on the Limits and Per-user overrides tabs.
        </p>
      </section>

      <section aria-label="Last 30 days" className="grid gap-4 lg:grid-cols-2">
        <Card title="SQL run time per day" note="Wall-clock time of governed statements.">
          <VizChart spec={charts.sql} ariaLabel="SQL run time per day" empty="No statements recorded yet." />
        </Card>
        <Card title="Queries and refusals" note="Statements run, and requests a quota refused.">
          <VizChart spec={charts.queries} ariaLabel="Queries and refusals per day" empty="No statements recorded yet." />
        </Card>
        <Card title="Exported rows per day" note="Rows written to downloads.">
          <VizChart spec={charts.exports} ariaLabel="Exported rows per day" empty="No exports recorded yet." />
        </Card>
        <Card title="AI tokens and spend per day" note="Tokens from this workspace's gateway calls; spend from the gateway request log.">
          <VizChart spec={charts.ai} ariaLabel="AI tokens and spend per day" empty="No AI requests recorded yet." />
        </Card>
        <Card title="Serverless spend per day" note="Estimated from worker uptime and hourly price.">
          <VizChart spec={charts.serverless} ariaLabel="Serverless spend per day" empty="No serverless workers ran in this period." />
        </Card>
        <Card title="Storage" note="Size of this workspace's data, one measurement per day.">
          <VizChart spec={charts.storage} ariaLabel="Storage per day" empty="Storage has not been measured yet." />
        </Card>
      </section>

      <section aria-label="Top users today">
        <SectionTitle>Biggest users today</SectionTitle>
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-4">
          {TOP_METRICS.map(({ metric, title, icon, hue, format }) => {
            const rows = data.top_users[metric] ?? [];
            return (
              <div key={metric} className="rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4">
                <h4 className="mb-3 flex items-center gap-2 font-semibold"><IconTile icon={icon} hue={hue} size="sm" />{title}</h4>
                {rows.length === 0 && <p className="text-[var(--muted)]">Nothing yet today.</p>}
                <ol className="grid gap-1.5">
                  {rows.map((r, i) => (
                    <li key={r.principal_id} className="flex items-baseline gap-2">
                      <span className="tnum w-4 shrink-0 text-[12px] text-[var(--faint)]">{i + 1}</span>
                      <span className="min-w-0 flex-1 truncate">{r.username}</span>
                      <span className="tnum shrink-0 text-[var(--muted)]">{format(r.amount)}</span>
                    </li>
                  ))}
                </ol>
              </div>
            );
          })}
        </div>
      </section>
    </div>
  );
}
