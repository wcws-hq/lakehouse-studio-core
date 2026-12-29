// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState, type CSSProperties } from "react";
import { ArrowDown, ArrowUp, Check, ChevronLeft, ChevronRight, X } from "lucide-react";
import { readableOn, scaleColor, useChartEnv } from "@/components/charts";
import type { DataResult, TableColumn, Viz } from "../types";
import { compareValues, toNumber, valueKind } from "./aggregate";
import { defaultFormat } from "./defaults";
import { formatValue } from "./format";
import { Message } from "./shared";

type Col = { col: TableColumn; idx: number; min: number; max: number };
type SortState = { idx: number; dir: "asc" | "desc" } | null;

const isNil = (v: unknown) => v === null || v === undefined;

function truthy(v: unknown): boolean {
  if (typeof v === "boolean") return v;
  if (typeof v === "number") return v !== 0;
  return typeof v === "string" && ["true", "yes", "y", "1"].includes(v.trim().toLowerCase());
}

function resolveColumns(viz: Viz, data: DataResult): Col[] {
  const defs: TableColumn[] =
    viz.columns.length > 0
      ? viz.columns.filter((c) => c.visible)
      : data.columns.map((field, i) => ({
          field,
          title: field,
          visible: true,
          align: valueKind(data.rows.map((r) => r[i])) === "num" ? "right" : "left",
          format: defaultFormat(),
          display: "text",
        }));
  return defs.flatMap((col) => {
    const idx = data.columns.indexOf(col.field);
    if (idx < 0) return [];
    let min = Infinity;
    let max = -Infinity;
    if (col.display === "bar" || col.display === "heat") {
      for (const r of data.rows) {
        const n = toNumber(r[idx]);
        if (n === null) continue;
        if (n < min) min = n;
        if (n > max) max = n;
      }
    }
    return [{ col, idx, min, max }];
  });
}

function Cell({ c, v, scheme, dark }: { c: Col; v: unknown; scheme: Viz["color_scheme"]; dark: boolean }) {
  const text = formatValue(v, c.col.format);
  if (isNil(v)) return null;
  switch (c.col.display) {
    case "boolean":
      return truthy(v) ? <Check size={14} className="inline text-[var(--ok)]" aria-label="Yes" /> : <X size={14} className="inline text-[var(--muted)]" aria-label="No" />;
    case "link":
      return typeof v === "string" && /^https?:\/\//i.test(v) ? (
        <a href={v} target="_blank" rel="noreferrer noopener" className="text-[var(--link)] hover:underline">
          {text}
        </a>
      ) : (
        <>{text}</>
      );
    case "bar": {
      const n = toNumber(v);
      const pct = n !== null && c.max > 0 ? Math.max(0, Math.min(100, (n / c.max) * 100)) : 0;
      return (
        <div className="relative -my-1 flex min-w-[80px] items-center py-1">
          <div className="absolute inset-y-[3px] left-0 rounded-[2px]" style={{ width: `${pct}%`, background: "color-mix(in srgb, var(--accent) 40%, transparent)" }} />
          <span className="relative w-full px-1" style={{ textAlign: c.col.align }}>
            {text}
          </span>
        </div>
      );
    }
    case "heat": {
      const n = toNumber(v);
      if (n === null) return <>{text}</>;
      const bg = scaleColor(scheme, c.max > c.min ? (n - c.min) / (c.max - c.min) : 0.5, dark);
      return (
        <div className="-mx-2 -my-1 px-2 py-1" style={{ background: bg, color: readableOn(bg) }}>
          {text}
        </div>
      );
    }
    default:
      return <>{text}</>;
  }
}

export default function TableView({ viz, data }: { viz: Viz; data: DataResult }) {
  const cols = useMemo(() => resolveColumns(viz, data), [viz, data]);
  const dark = useChartEnv()?.tokens.dark ?? true;
  const [sort, setSort] = useState<SortState>(null);
  const [page, setPage] = useState(0);

  const order = useMemo(() => {
    const idx = data.rows.map((_, i) => i);
    if (!sort) return idx;
    const dir = sort.dir === "asc" ? 1 : -1;
    return idx.sort((a, b) => {
      const va = data.rows[a][sort.idx];
      const vb = data.rows[b][sort.idx];
      if (isNil(va) || isNil(vb)) return isNil(va) === isNil(vb) ? 0 : isNil(va) ? 1 : -1;
      return dir * compareValues(va, vb);
    });
  }, [data, sort]);

  if (cols.length === 0) return <Message>Select fields to visualize.</Message>;

  const pageSize = viz.page_size > 0 ? Math.floor(viz.page_size) : 25;
  const pages = Math.max(1, Math.ceil(order.length / pageSize));
  const current = Math.min(page, pages - 1);
  const start = current * pageSize;
  const visible = order.slice(start, start + pageSize);

  const toggleSort = (idx: number) => {
    setPage(0);
    setSort((s) => (s?.idx !== idx ? { idx, dir: "asc" } : s.dir === "asc" ? { idx, dir: "desc" } : null));
  };

  const headBase: CSSProperties = { position: "sticky", top: 0 };
  const pagerBtn = "inline-flex h-6 w-6 items-center justify-center rounded text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)] disabled:pointer-events-none disabled:opacity-40";

  return (
    <div className="flex h-full w-full min-h-0 flex-col">
      <div className="min-h-0 flex-1 overflow-auto">
        <table className="w-full border-separate border-spacing-0 text-[12px]">
          <thead>
            <tr>
              <th className="z-[2] w-10 border-b border-r border-[var(--divider)] bg-[var(--raised)] px-2 py-1.5 text-center font-normal text-[var(--faint)]" style={{ ...headBase, left: 0 }}>
                #
              </th>
              {cols.map((c) => {
                const active = sort?.idx === c.idx;
                return (
                  <th key={c.col.field} className="z-[1] whitespace-nowrap border-b border-[var(--divider)] bg-[var(--raised)] p-0 font-medium text-[var(--text)]" style={{ ...headBase, textAlign: c.col.align }} aria-sort={active ? (sort.dir === "asc" ? "ascending" : "descending") : "none"}>
                    <button type="button" onClick={() => toggleSort(c.idx)} className="inline-flex w-full items-center gap-1 px-2 py-1.5 hover:bg-[var(--hover)]" style={{ justifyContent: c.col.align === "right" ? "flex-end" : c.col.align === "center" ? "center" : "flex-start" }}>
                      <span>{c.col.title || c.col.field}</span>
                      {active && (sort.dir === "asc" ? <ArrowUp size={12} /> : <ArrowDown size={12} />)}
                    </button>
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {visible.map((ri, n) => (
              <tr key={ri} className="group">
                <td className="sticky left-0 border-b border-r border-[var(--divider)] bg-[var(--panel)] px-2 py-1 text-center tabular-nums text-[var(--faint)] group-hover:bg-[var(--raised)]">{start + n + 1}</td>
                {cols.map((c) => (
                  <td key={c.col.field} className="max-w-[320px] truncate whitespace-nowrap border-b border-[var(--divider)] px-2 py-1 tabular-nums text-[var(--text)] group-hover:bg-[var(--hover)]" style={{ textAlign: c.col.align }}>
                    <Cell c={c} v={data.rows[ri][c.idx]} scheme={viz.color_scheme} dark={dark} />
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="flex shrink-0 items-center justify-end gap-2 border-t border-[var(--divider)] px-2 py-1 text-[11px] text-[var(--muted)]">
        <span className="tabular-nums">{order.length === 0 ? "0 rows" : `${start + 1}-${start + visible.length} of ${order.length}`}</span>
        <button type="button" className={pagerBtn} disabled={current === 0} onClick={() => setPage(current - 1)} aria-label="Previous page">
          <ChevronLeft size={14} />
        </button>
        <button type="button" className={pagerBtn} disabled={current >= pages - 1} onClick={() => setPage(current + 1)} aria-label="Next page">
          <ChevronRight size={14} />
        </button>
      </div>
    </div>
  );
}
