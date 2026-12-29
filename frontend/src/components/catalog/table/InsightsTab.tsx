// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useRef, useState, type ReactNode } from "react";
import { ChartActions, VizChart, type CartesianSpec, type ChartHandle } from "@/components/charts";
import { Button, Select, Table, hueColor, type Column, type Hue } from "@/components/shell";
import { ago, cat, enc, type Overview } from "../api";
import { ErrorBox, Loading, useAsync } from "../ui";

type Profile = { column: string; type: string; nulls: number; distinct: number; min: string | null; max: string | null };
type Insights = {
  usage: { views: number; last_viewed: string | null; favorites: number }; row_count: number; downstream_count: number; upstream_count: number;
  profile: Profile[]; profile_level: "full" | "counts";
};

const PROFILE_BARS = 20;
const BINS = 10;
const NUMERIC_TYPE = /^(u?(tiny|small|big|huge)?int(eger)?\d*|decimal|numeric|double|float\d*|real)\b/i;

function ChartCard({ title, note, spec, height, controls, empty }: { title: string; note?: ReactNode; spec: CartesianSpec | null; height: number; controls?: ReactNode; empty: string }) {
  const handle = useRef<ChartHandle>(null);
  return (
    <div className="min-w-0 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-4">
      <div className="mb-2 flex items-center gap-2">
        <div className="min-w-0 flex-1">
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

/** Largest values first, capped so a very wide table stays readable. */
function topColumns(profile: Profile[], pick: (p: Profile) => number) {
  return [...profile].sort((a, b) => pick(b) - pick(a)).slice(0, PROFILE_BARS);
}

const barHeight = (n: number) => Math.min(520, Math.max(120, n * 26 + 48));

function ProfileCharts({ profile, rows }: { profile: Profile[]; rows: number }) {
  const [log, setLog] = useState(false);
  const capped = profile.length > PROFILE_BARS ? `Top ${PROFILE_BARS} of ${profile.length} columns` : undefined;
  const nulls = useMemo<CartesianSpec | null>(() => {
    if (rows === 0) return null;
    const cols = topColumns(profile, (p) => p.nulls);
    const share = (n: number) => `${Number(((n / rows) * 100).toFixed(1))}%`;
    return {
      type: "cartesian", horizontal: true, stack: "none", legend: "hidden", labels: true,
      categories: cols.map((c) => c.column),
      y: { format: (v) => `${v}%`, min: 0 },
      series: [{ name: "Null share", kind: "bar", values: cols.map((c) => (c.nulls / rows) * 100), format: (v) => `${Number(v.toFixed(1))}%` }],
      extras: cols.map((c) => [{ label: "Nulls", value: `${c.nulls.toLocaleString()} of ${rows.toLocaleString()} (${share(c.nulls)})` }]),
    };
  }, [profile, rows]);
  const distinct = useMemo<CartesianSpec>(() => {
    const cols = topColumns(profile, (p) => p.distinct);
    return {
      type: "cartesian", horizontal: true, stack: "none", legend: "hidden", labels: true,
      categories: cols.map((c) => c.column),
      // Headroom keeps the label of the longest bar inside the plot.
      y: { log, max: log ? undefined : Math.ceil(Math.max(1, ...cols.map((c) => c.distinct)) * 1.12) },
      series: [{ name: "Distinct values", kind: "bar", values: cols.map((c) => c.distinct) }],
    };
  }, [profile, log]);
  const height = barHeight(Math.min(profile.length, PROFILE_BARS));
  return (
    <div className="mb-3 grid gap-3 @3xl:grid-cols-2">
      <ChartCard title="Null share by column" note={capped} spec={nulls} height={height} empty="The table has no rows." />
      <ChartCard title="Distinct values by column" note={capped} spec={distinct} height={height} empty="No columns to chart."
        controls={<Button size="sm" variant={log ? "primary" : "default"} aria-pressed={log} onClick={() => setLog(!log)}>Log scale</Button>} />
    </div>
  );
}

type Sample = { columns: { name: string; type: string }[]; rows: unknown[][]; limit: number };

/** Distribution of one column over the first rows the sample endpoint returns: a histogram for numbers, the most frequent values otherwise. */
function Distribution({ ov, column }: { ov: Overview; column: Profile }) {
  const sample = useAsync(() => cat<Sample>(`/table/${enc(ov.catalog)}/${enc(ov.schema)}/${enc(ov.name)}/sample?limit=1000`), ov.fqn);
  const model = useMemo(() => {
    if (!sample.data) return null;
    const idx = sample.data.columns.findIndex((c) => c.name === column.column);
    if (idx < 0) return null;
    const raw = sample.data.rows.map((r) => r[idx]).filter((v) => v !== null && v !== undefined);
    const total = sample.data.rows.length;
    const note = `${raw.length.toLocaleString()} non-null of ${total.toLocaleString()} sampled rows`;
    if (raw.length === 0) return { spec: null, note };
    const nums = NUMERIC_TYPE.test(column.type) ? raw.map(Number).filter(Number.isFinite) : [];
    if (nums.length === raw.length) {
      const lo = Math.min(...nums);
      const hi = Math.max(...nums);
      const bins = hi === lo ? 1 : BINS;
      const width = (hi - lo) / bins;
      const counts = new Array<number>(bins).fill(0);
      for (const v of nums) counts[Math.min(bins - 1, width === 0 ? 0 : Math.floor((v - lo) / width))]++;
      const fmt = (v: number) => Number(v.toPrecision(4)).toLocaleString("en-US");
      const spec: CartesianSpec = {
        type: "cartesian", stack: "none", legend: "hidden", categoryGap: "4%",
        categories: counts.map((_, i) => (bins === 1 ? fmt(lo) : `${fmt(lo + i * width)} to ${fmt(lo + (i + 1) * width)}`)),
        y: { title: "Rows" }, series: [{ name: "Rows", kind: "bar", values: counts }],
      };
      return { spec, note };
    }
    const freq = new Map<string, number>();
    for (const v of raw) {
      const key = typeof v === "object" ? JSON.stringify(v) : String(v);
      freq.set(key, (freq.get(key) ?? 0) + 1);
    }
    const top = [...freq].sort((a, b) => b[1] - a[1]).slice(0, PROFILE_BARS);
    const spec: CartesianSpec = {
      type: "cartesian", horizontal: true, stack: "none", legend: "hidden", labels: true,
      categories: top.map(([k]) => k), y: { max: Math.ceil(top[0][1] * 1.12) }, series: [{ name: "Rows", kind: "bar", values: top.map(([, n]) => n) }],
    };
    return { spec, note: `${note}, ${freq.size.toLocaleString()} distinct${freq.size > top.length ? `, top ${top.length} shown` : ""}` };
  }, [sample.data, column]);
  if (sample.error) return <ErrorBox message={sample.error} />;
  return <ChartCard title={`Values in ${column.column}`} note={model?.note ?? "Loading sample..."} spec={model?.spec ?? null} height={model?.spec?.horizontal ? barHeight(model.spec.categories?.length ?? 1) : 240} empty={sample.loading ? "Loading sample..." : "The sample holds no values for this column."} />;
}

function Drilldown({ ov, profile }: { ov: Overview; profile: Profile[] }) {
  const [name, setName] = useState<string | null>(null);
  const column = profile.find((p) => p.column === name);
  return (
    <div className="mb-3 flex flex-col gap-3">
      <div className="flex items-center gap-3">
        <span className="font-semibold">Column distribution</span>
        <Select aria-label="Column to inspect" className="w-[240px]" placeholder="Choose a column" value={name} onChange={setName} options={profile.map((p) => ({ value: p.column, label: p.column }))} />
        <span className="text-[12px] text-[var(--muted)]">Based on a sample of up to 1,000 rows.</span>
      </div>
      {column && <Distribution key={column.column} ov={ov} column={column} />}
    </div>
  );
}

function Stat({ label, value, hue }: { label: string; value: React.ReactNode; hue: Hue }) {
  return (
    <div className="min-w-0 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-4 py-3" style={{ boxShadow: `inset 0 2px 0 ${hueColor(hue)}` }}>
      <div className="truncate text-[var(--muted)]">{label}</div>
      <div className="mt-1 text-[20px] font-semibold leading-7">{value}</div>
    </div>
  );
}

export default function InsightsTab({ ov }: { ov: Overview }) {
  const q = useAsync(() => cat<Insights>(`/table/${enc(ov.catalog)}/${enc(ov.schema)}/${enc(ov.name)}/insights`), ov.fqn);
  if (q.error) return <ErrorBox message={q.error} />;
  if (!q.data) return <Loading label="Profiling columns..." />;
  const d = q.data;
  const dash = <span className="text-[var(--muted)]">-</span>;
  const columns: Column<Profile>[] = [
    { key: "column", header: "Column", width: "22%", cell: (p) => <span className="mono">{p.column}</span> },
    { key: "type", header: "Type", width: "14%", cell: (p) => <span className="text-[var(--muted)]">{p.type.toLowerCase()}</span> },
    { key: "nulls", header: "Nulls", width: "16%", cell: (p) => <>{p.nulls.toLocaleString()}{d.row_count > 0 && <span className="text-[var(--muted)]"> ({Math.round((p.nulls / d.row_count) * 100)}%)</span>}</> },
    { key: "distinct", header: "Distinct", width: "12%", cell: (p) => p.distinct.toLocaleString() },
    { key: "min", header: "Min", cell: (p) => <span className="mono" title={p.min ?? ""}>{p.min ?? dash}</span> },
    { key: "max", header: "Max", cell: (p) => <span className="mono" title={p.max ?? ""}>{p.max ?? dash}</span> },
  ];
  return (
    <div className="flex flex-col gap-6">
      <section>
        <h3 className="mb-3 text-[16px] font-semibold leading-6">Usage in this workspace</h3>
        <div className="grid grid-cols-2 gap-3 @3xl:grid-cols-3 @5xl:grid-cols-5">
          <Stat label="Rows" hue="blue" value={d.row_count.toLocaleString()} />
          <Stat label="Times opened" hue="violet" value={d.usage.views} />
          <Stat label="Last opened" hue="cyan" value={<span className="text-[15px]">{d.usage.last_viewed ? ago(d.usage.last_viewed) : "Never"}</span>} />
          <Stat label="Upstream tables" hue="emerald" value={d.upstream_count} />
          <Stat label="Downstream tables" hue="amber" value={d.downstream_count} />
        </div>
      </section>
      <section>
        <h3 className="mb-3 text-[16px] font-semibold leading-6">Column profile</h3>
        {d.profile.length > 0 && <ProfileCharts profile={d.profile} rows={d.row_count} />}
        {d.profile.length > 0 && <Drilldown ov={ov} profile={d.profile} />}
        <div className="overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--surface-1)]">
          <Table columns={columns} rows={d.profile} rowKey={(p) => p.column}
            empty={<div className="px-4 py-10 text-center text-[var(--muted)]">The engine could not profile this table.</div>} />
        </div>
        {d.profile_level === "counts" && <div className="mt-2 text-[var(--muted)]">Min and max are unavailable because a column type does not support ordering.</div>}
      </section>
    </div>
  );
}
