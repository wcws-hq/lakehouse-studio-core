// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useRef, useState, type ReactNode } from "react";
import { ChartActions, VizChart, type CartesianSpec, type ChartHandle } from "@/components/charts";
import { Select, Skeleton } from "@/components/shell";
import { LoadError, Notice, TrendChart, useFetch, type TrendSeries } from "../shared";
import type { TableRef } from "@/components/catalog/api";
import { fmt, profileUrl, type Metric, type Trend } from "./types";

const BARS = 20;
const barHeight = (n: number) => Math.min(520, Math.max(120, n * 26 + 48));

function ChartCard({ title, note, spec, height, controls, empty }: { title: string; note?: ReactNode; spec: CartesianSpec | null; height: number; controls?: ReactNode; empty: string }) {
  const handle = useRef<ChartHandle>(null);
  return (
    <div className="min-w-0 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-4">
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <div className="min-w-0 flex-1 basis-40">
          <div className="font-semibold">{title}</div>
          {note && <div className="text-[12px] text-[var(--muted)]">{note}</div>}
        </div>
        {controls}
        <ChartActions handle={handle} spec={spec} name={title} />
      </div>
      <div style={{ height }}><VizChart ref={handle} spec={spec} ariaLabel={title} empty={empty} /></div>
    </div>
  );
}

/** Null share of the columns with the most nulls, as bars. */
function NullShare({ columns }: { columns: Metric[] }) {
  const known = useMemo(() => columns.filter((c) => (c.status === "ok" || c.status === "sensitive") && c.percent_null !== null), [columns]);
  const cols = useMemo(() => [...known].sort((a, b) => (b.percent_null ?? 0) - (a.percent_null ?? 0)).slice(0, BARS), [known]);
  const spec = useMemo<CartesianSpec | null>(() => (cols.length === 0 ? null : {
    type: "cartesian", horizontal: true, stack: "none", legend: "hidden", labels: true, categories: cols.map((c) => c.column),
    y: { format: (v) => `${v}%`, min: 0 },
    series: [{ name: "Null share", kind: "bar", values: cols.map((c) => c.percent_null ?? 0), format: (v) => `${Number(v.toFixed(1))}%` }],
    extras: cols.map((c) => [{ label: "Nulls", value: `${fmt(c.num_nulls)} of ${fmt((c.count ?? 0) + (c.num_nulls ?? 0))} profiled rows` }]),
  }), [cols]);
  const capped = known.length > BARS ? `The ${BARS} columns with the most nulls` : undefined;
  return <ChartCard title="Null share by column" note={capped} spec={spec} height={barHeight(cols.length)} empty="No column has been measured." />;
}

/** The values of one column: the count of each value when it keeps them, else the histogram of a number. */
function Distribution({ columns }: { columns: Metric[] }) {
  const shown = useMemo(() => columns.filter((c) => c.status === "ok" && (c.distribution || c.histogram)), [columns]);
  const [picked, setPicked] = useState<string | null>(null);
  const column = shown.find((c) => c.column === picked) ?? shown[0] ?? null;
  const model = useMemo(() => {
    if (!column) return null;
    if (column.distribution) {
      const top = column.distribution.slice(0, BARS);
      const spec: CartesianSpec = {
        type: "cartesian", horizontal: true, stack: "none", legend: "hidden", labels: true, categories: top.map(([v]) => v),
        y: { max: Math.ceil(Math.max(1, top[0]?.[1] ?? 1) * 1.12) }, series: [{ name: "Rows", kind: "bar", values: top.map(([, n]) => n) }],
      };
      return { spec, note: `${fmt(column.distribution.length)} distinct value${column.distribution.length === 1 ? "" : "s"}${column.distribution.length > top.length ? `, top ${top.length} shown` : ""}`, height: barHeight(top.length) };
    }
    const h = column.histogram;
    if (!h) return null;
    const bins = h.counts.length;
    const width = bins > 0 ? (h.hi - h.lo) / bins : 0;
    const spec: CartesianSpec = {
      type: "cartesian", stack: "none", legend: "hidden", categoryGap: "4%", categories: h.counts.map((_, i) => (width === 0 ? fmt(h.lo) : `${fmt(h.lo + i * width)} to ${fmt(h.lo + (i + 1) * width)}`)),
      y: { title: "Rows" }, series: [{ name: "Rows", kind: "bar", values: h.counts }],
    };
    return { spec, note: "Rows per value range, over the range of this run", height: 240 };
  }, [column]);
  return (
    <ChartCard title={column ? `Values in ${column.column}` : "Values by column"} note={model?.note} spec={model?.spec ?? null} height={model?.height ?? 160}
      empty="No column keeps its values: a column needs at most 50 distinct values that repeat, or to be a number."
      controls={shown.length > 1 ? <Select aria-label="Column to chart" className="w-[180px] max-w-full" value={column?.column ?? null} onChange={setPicked} options={shown.map((c) => ({ value: c.column, label: c.column }))} /> : undefined} />
  );
}

/** How the table and one column moved over the successful runs. */
function Trends({ table, columns, version }: { table: TableRef; columns: Metric[]; version: string }) {
  const choices = useMemo(() => columns.filter((c) => c.status === "ok" || c.status === "sensitive"), [columns]);
  const [picked, setPicked] = useState<string | null>(null);
  const column = choices.find((c) => c.column === picked)?.column ?? choices[0]?.column ?? null;
  const trend = useFetch<Trend>(`${profileUrl(table)}/trend?limit=60${column ? `&column=${encodeURIComponent(column)}` : ""}&v=${version}`);
  const points = useMemo(() => (trend.data?.column === column ? trend.data.points : []), [trend.data, column]);
  const rowSeries = useMemo<TrendSeries[]>(() => [{ name: "Rows", tone: "accent", points: points.filter((p) => p.row_count !== null).map((p) => [p.at, p.row_count]) }], [points]);
  const nullSeries = useMemo<TrendSeries[]>(() => [{ name: "Null share", tone: "warn", points: points.filter((p) => p.percent_null !== null).map((p) => [p.at, p.percent_null]) }], [points]);
  if (trend.error) return <Notice tone="err"><LoadError message={trend.error} onRetry={trend.reload} /></Notice>;
  if (!trend.data) return <div className="grid gap-3 @3xl:grid-cols-2"><Skeleton className="h-[240px] w-full" /><Skeleton className="h-[240px] w-full" /></div>;
  return (
    <div className="grid gap-3 @3xl:grid-cols-2">
      <div className="min-w-0 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-4">
        <div className="mb-2 font-semibold">Rows over runs</div>
        <TrendChart series={rowSeries} height={220} format={(v) => fmt(Math.round(v))} ariaLabel="Rows of the table in each run" empty="Two runs are needed to draw a trend." />
      </div>
      <div className="min-w-0 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-4">
        <div className="mb-2 flex flex-wrap items-center gap-2">
          <div className="min-w-0 flex-1 basis-32 font-semibold">Null share over runs</div>
          {choices.length > 1 && <Select aria-label="Column for the trend" className="w-[180px] max-w-full" value={column} onChange={setPicked} options={choices.map((c) => ({ value: c.column, label: c.column }))} />}
        </div>
        <TrendChart series={nullSeries} percent height={220} ariaLabel={`Null share of ${column ?? "a column"} in each run`} empty="Two runs are needed to draw a trend." />
      </div>
    </div>
  );
}

export default function ProfileCharts({ table, columns, version }: { table: TableRef; columns: Metric[]; version: string }) {
  return (
    <div className="flex flex-col gap-3">
      <div className="grid gap-3 @3xl:grid-cols-2">
        <NullShare columns={columns} />
        <Distribution columns={columns} />
      </div>
      <Trends table={table} columns={columns} version={version} />
    </div>
  );
}
