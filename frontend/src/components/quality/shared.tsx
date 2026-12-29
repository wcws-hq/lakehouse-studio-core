// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, type ReactNode } from "react";
import { CircleAlert, Info, TriangleAlert } from "lucide-react";
import { api } from "@/app/lib";
import { Chart } from "@/components/charts/Chart";
import { useChartEnv } from "@/components/charts";
import { Badge, Button, IconTile, Select, Skeleton, cx, type BadgeTone, type Hue, type SelectOption } from "@/components/shell";
import { Check } from "@/components/admin/ui";
import { useFetch } from "@/components/jobs/ui";

export { api, useFetch };

type TreeTable = { name: string; type: string };
type Tree = { engine: string; catalogs: { name: string; schemas: { name: string; tables: TreeTable[] }[] }[] };

/** Every table and view of the selected catalog engine as `catalog.schema.table`. */
function useTableNames(): { names: string[]; loading: boolean; error: string | null } {
  const tree = useFetch<Tree>("/api/catalog/tree");
  const names = useMemo(
    () => (tree.data?.catalogs ?? []).flatMap((c) => c.schemas.flatMap((s) => s.tables.map((t) => `${c.name}.${s.name}.${t.name}`))).sort(),
    [tree.data],
  );
  return { names, loading: !tree.data && !tree.error, error: tree.error };
}

/** Dropdown of tables; `allowAll` adds an "All tables" entry whose value is the empty string. A value the list does not hold (a link to a dropped table, a list that failed to load) stays selectable so the page still shows what it was asked for. */
export function TablePicker({ value, onChange, allowAll, className, placeholder = "Choose a table" }:
  { value: string; onChange: (fqn: string) => void; allowAll?: boolean; className?: string; placeholder?: string }) {
  const { names, loading, error } = useTableNames();
  const options: SelectOption[] = [...(allowAll ? [{ value: "", label: "All tables" }] : []), ...(value && !names.includes(value) ? [{ value, label: value }] : []), ...names.map((n) => ({ value: n, label: n }))];
  return <Select value={value} onChange={onChange} options={options} placeholder={error ? "The tables could not be read" : loading ? "Reading tables..." : placeholder} className={className ?? "min-w-[280px]"} aria-label="Table" />;
}

/** A failed read inside a card or table: the message and a Retry button, never an empty state that claims there is nothing. */
export function LoadError({ message, onRetry }: { message: string; onRetry: () => void }) {
  return <span className="inline-flex flex-wrap items-center gap-3">{message}<Button size="sm" onClick={onRetry}>Retry</Button></span>;
}

/** Titled panel of the quality pages: an optional tinted icon, a title with a one line hint, actions on the right and a body. `flush` drops the body padding for tables. */
export function Card({ title, hint, icon, hue = "blue", actions, children, className, flush }:
  { title?: ReactNode; hint?: ReactNode; icon?: ReactNode; hue?: Hue; actions?: ReactNode; children: ReactNode; className?: string; flush?: boolean }) {
  return (
    <section className={cx("min-w-0 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] shadow-[var(--shadow-card)]", className)}>
      {(title || actions) && (
        <header className="flex flex-wrap items-center gap-3 px-4 pt-3.5">
          {icon && <IconTile icon={icon} hue={hue} size="sm" />}
          <div className="min-w-0 flex-1">
            <h2 className="truncate text-[14px] font-semibold leading-5">{title}</h2>
            {hint && <p className="text-[12px] leading-4 text-[var(--muted)]">{hint}</p>}
          </div>
          {actions && <div className="flex max-w-full flex-wrap items-center gap-2">{actions}</div>}
        </header>
      )}
      <div className={flush ? "pt-2" : cx("px-4 pb-4", title || actions ? "pt-3" : "pt-4")}>{children}</div>
    </section>
  );
}

/** Row of `Stat` cards: equal columns that never leave one card alone on a second row (five cards still fit the 1100px layout). */
export function StatRow({ children }: { children: ReactNode }) {
  return <div className="grid gap-3 [grid-template-columns:repeat(auto-fit,minmax(148px,1fr))]">{children}</div>;
}

/** Placeholder for a `StatRow` while its data loads, so the page does not jump when the numbers arrive. */
export function StatRowSkeleton({ count = 4 }: { count?: number }) {
  return <StatRow>{Array.from({ length: count }, (_, i) => <Skeleton key={i} className="h-[70px] rounded-xl" />)}</StatRow>;
}

/** Headline number with a tinted icon, for the summary rows at the top of a page. `tone` colors the number when it is above zero. */
export function Stat({ label, value, icon, hue = "blue", tone, sub }: { label: string; value: ReactNode; icon: ReactNode; hue?: Hue; tone?: "ok" | "warn" | "err"; sub?: ReactNode }) {
  const color = tone === "ok" ? "text-[var(--ok)]" : tone === "warn" ? "text-[var(--warn)]" : tone === "err" ? "text-[var(--err)]" : "text-[var(--text)]";
  return (
    <div className="flex min-w-0 items-center gap-2.5 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] px-3.5 py-3 shadow-[var(--shadow-card)]">
      <IconTile icon={icon} hue={hue} size="md" />
      <div className="min-w-0">
        <div className={cx("text-[22px] font-semibold leading-7 tabular-nums tracking-[-0.02em]", value === 0 ? "text-[var(--text)]" : color)}>{value}</div>
        <div className="line-clamp-2 text-[12px] leading-4 text-[var(--muted)]" title={label}>{label}</div>
        {sub && <div className="truncate text-[12px] leading-4 text-[var(--faint)]">{sub}</div>}
      </div>
    </div>
  );
}

const STATUS_TONE: Record<string, BadgeTone> = {
  passed: "ok", success: "ok", ok: "ok", clean: "ok", compatible: "ok", resolved: "ok", fresh: "ok",
  failed: "err", fail: "err", error: "err", breaking: "err", broken: "err", critical: "err", high: "err",
  warning: "warn", warn: "warn", medium: "warn", stale: "warn", drift: "warn", muted: "neutral", acknowledged: "info",
  running: "info", low: "info", info: "info", none: "neutral",
};

export function StatusBadge({ status, children }: { status: string; children?: ReactNode }) {
  const tone = STATUS_TONE[status.toLowerCase()] ?? "neutral";
  return <Badge tone={tone} dot={tone !== "neutral"}>{children ?? status}</Badge>;
}

/** Checkbox without visible text, for a table cell or a grid: the label is read out by screen readers only. */
export function CellCheck({ checked, onChange, label, disabled, title }: { checked: boolean; onChange: (v: boolean) => void; label: string; disabled?: boolean; title?: string }) {
  return <span title={title} className="inline-flex"><Check checked={checked} disabled={disabled} onChange={onChange}><span className="sr-only">{label}</span></Check></span>;
}

const NOTICE: Record<"info" | "warn" | "err", { cls: string; icon: ReactNode }> = {
  info: { cls: "border-[var(--accent-line)] bg-[var(--info-bg)]", icon: <Info size={16} className="text-[var(--accent-text)]" /> },
  warn: { cls: "border-[var(--accent-5-line)] bg-[var(--warn-bg)]", icon: <TriangleAlert size={16} className="text-[var(--warn)]" /> },
  err: { cls: "border-[var(--accent-6-line)] bg-[var(--err-bg)]", icon: <CircleAlert size={16} className="text-[var(--err)]" /> },
};

/** Inline message bar with an icon: a warning that qualifies the numbers below it, or a failure. Errors are announced to screen readers. */
export function Notice({ tone = "warn", children, className }: { tone?: "info" | "warn" | "err"; children: ReactNode; className?: string }) {
  const n = NOTICE[tone];
  return (
    <div role={tone === "err" ? "alert" : "note"} className={cx("flex items-start gap-2.5 rounded-lg border px-3 py-2 text-[12px] leading-5", n.cls, className)}>
      <span className="mt-0.5 shrink-0">{n.icon}</span>
      <div className="min-w-0 flex-1 break-words">{children}</div>
    </div>
  );
}

export type TrendSeries = {
  name: string;
  /** [epoch ms, value] pairs in time order. */
  points: [number, number | null][];
  kind?: "line" | "scatter";
  tone?: "ok" | "warn" | "err" | "accent";
  /** Dashed reference line drawn through the whole range (a threshold, a mean). */
  dashed?: boolean;
};

/** Time series chart used by pass rate trends and anomaly timelines. `percent` formats the axis as 0 to 100 percent; `format` renders axis and tooltip values (units). */
export function TrendChart({ series, percent, height = 220, empty = "No data yet", ariaLabel, format }:
  { series: TrendSeries[]; percent?: boolean; height?: number; empty?: ReactNode; ariaLabel?: string; format?: (v: number) => string }) {
  const env = useChartEnv();
  const option = useMemo(() => {
    if (!env || series.every((s) => s.points.length === 0)) return null;
    const tone = { ok: env.tokens.ok, warn: env.tokens.warn, err: env.tokens.err, accent: env.tokens.accent };
    return {
      animation: false,
      grid: { left: format ? 76 : 48, right: 16, top: 24, bottom: 32 },
      tooltip: { trigger: "axis", ...(format ? { valueFormatter: (v: unknown) => (typeof v === "number" ? format(v) : String(v ?? "-")) } : {}) },
      legend: series.length > 1 ? { top: 0, textStyle: { color: env.tokens.muted } } : undefined,
      xAxis: { type: "time" },
      yAxis: { type: "value", ...(percent ? { min: 0, max: 100, axisLabel: { formatter: "{value}%" } } : { scale: true, ...(format ? { axisLabel: { formatter: (v: number) => format(v) } } : {}) }) },
      series: series.map((s) => ({
        name: s.name, type: s.kind ?? "line", data: s.points, showSymbol: (s.kind ?? "line") === "scatter" || s.points.length < 40,
        symbolSize: s.kind === "scatter" ? 11 : 6, smooth: false, connectNulls: true,
        ...(s.tone ? { itemStyle: { color: tone[s.tone] }, lineStyle: { color: tone[s.tone], type: s.dashed ? "dashed" : "solid" } } : {}),
      })),
    };
  }, [env, series, percent, format]);
  return <Chart option={option} empty={empty} ariaLabel={ariaLabel} style={{ height }} className="w-full" />;
}

export function pct(n: number | null | undefined, digits = 1): string {
  return n === null || n === undefined ? "-" : `${n.toFixed(digits)}%`;
}

export function when(ms: number | string | null | undefined): string {
  if (ms === null || ms === undefined || ms === "") return "Never";
  const d = new Date(ms);
  return Number.isNaN(d.getTime()) ? String(ms) : d.toLocaleString();
}

/** Short date and time for table cells ("Oct 15, 9:16 AM", with the year when it is not the current one). */
export function whenShort(ms: number | string | null | undefined): string {
  if (ms === null || ms === undefined || ms === "") return "Never";
  const d = new Date(ms);
  if (Number.isNaN(d.getTime())) return String(ms);
  return d.toLocaleString([], { month: "short", day: "numeric", ...(d.getFullYear() === new Date().getFullYear() ? null : { year: "numeric" }), hour: "numeric", minute: "2-digit" });
}

/** POST/PUT/DELETE helper: JSON in, JSON out; failures are toasted by `api` unless `quiet` (a form that shows the error itself). */
export function send<T>(method: "POST" | "PUT" | "DELETE" | "PATCH", path: string, body?: unknown, quiet?: boolean): Promise<T> {
  return api<T>(path, { method, body: body === undefined ? undefined : JSON.stringify(body), quiet });
}
