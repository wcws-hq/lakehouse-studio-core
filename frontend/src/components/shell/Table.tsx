// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import type { CSSProperties, ReactNode } from "react";
import { ArrowDown, ArrowUp, ChevronsUpDown } from "lucide-react";
import { Skeleton } from "./Skeleton";
import { cx } from "./cx";

export type Column<T> = {
  key: string;
  header: ReactNode;
  cell: (row: T, index: number) => ReactNode;
  /** CSS width, for example "120px" or "20%". Columns without a width share the rest. */
  width?: string;
  align?: "left" | "right" | "center";
  sortable?: boolean;
  className?: string;
};
export type SortState = { key: string; dir: "asc" | "desc" };

export type TableDensity = "comfortable" | "dense";
const DENSITY_ROW: Record<TableDensity, string> = { comfortable: "38px", dense: "30px" };
const SKELETON_ROWS = 6;
const SKELETON_WIDTH = ["72%", "54%", "84%", "46%", "64%"];

/**
 * Data table: 12px semibold muted headers that stay pinned while the table scrolls (give it `maxHeight`, or place it in a
 * scrolling parent without overflow of its own), 1px hairline rows, tabular numerals, a hover fill, optional zebra rows.
 * Row height follows the app-wide density preference (html[data-density], set in Settings > Preferences) unless `density` is passed.
 * Sorting is controlled by the parent through `sort`/`onSort`. While `loading` with no rows it shows skeleton rows. `minWidth` (px) keeps a wide table readable in a
 * narrow container: it scrolls sideways instead of squeezing a column to nothing.
 */
export function Table<T>({ columns, rows, rowKey, onRowClick, sort, onSort, loading, empty, error, className, rowClassName, selectedKey, density, zebra, maxHeight, minWidth }:
  { columns: Column<T>[]; rows: T[]; rowKey: (row: T, index: number) => string; onRowClick?: (row: T) => void; sort?: SortState | null; onSort?: (s: SortState) => void;
    loading?: boolean; empty?: ReactNode; error?: ReactNode; className?: string; rowClassName?: (row: T) => string | undefined; selectedKey?: string | null;
    density?: TableDensity; zebra?: boolean; maxHeight?: number | string; minWidth?: number }) {
  const align = (a?: string) => (a === "right" ? "text-right" : a === "center" ? "text-center" : "text-left");
  const toggle = (c: Column<T>) => {
    if (!c.sortable || !onSort) return;
    onSort({ key: c.key, dir: sort?.key === c.key && sort.dir === "asc" ? "desc" : "asc" });
  };
  const style: CSSProperties = { ...(density ? { "--row-h": DENSITY_ROW[density] } : null), ...(maxHeight !== undefined ? { maxHeight } : null) } as CSSProperties;
  const skeleton = !!loading && rows.length === 0 && !error;
  // Without an explicit minWidth the table still never squeezes a column below 120px (fixed px widths count in full): a narrow container scrolls it sideways.
  const floor = minWidth ?? columns.reduce((n, c) => n + (c.width?.endsWith("px") ? parseFloat(c.width) : 120), 0);
  return (
    <div tabIndex={minWidth || maxHeight !== undefined ? 0 : undefined} className={cx("relative w-full", maxHeight !== undefined ? "overflow-auto" : "overflow-x-auto", className)} style={style}>
      <table aria-busy={skeleton || undefined} style={{ minWidth: floor }} className="w-full table-fixed border-separate border-spacing-0 text-[13px]">
        <colgroup>{columns.map((c) => <col key={c.key} style={c.width ? { width: c.width } : undefined} />)}</colgroup>
        <thead>
          <tr>
            {columns.map((c) => {
              const on = sort?.key === c.key;
              return (
                <th key={c.key} scope="col" aria-sort={on ? (sort.dir === "asc" ? "ascending" : "descending") : undefined}
                  className={cx("sticky top-0 z-[1] h-[var(--row-h)] whitespace-nowrap border-b border-[var(--line)] bg-[var(--bg)] px-3 text-[12px] font-semibold tracking-wide text-[var(--muted)]", align(c.align),
                    c.sortable && "group cursor-pointer select-none hover:text-[var(--text)]", on && "text-[var(--text)]")}
                  onClick={() => toggle(c)}>
                  <span className="inline-flex items-center gap-1">
                    {c.header}
                    {on ? (sort.dir === "asc" ? <ArrowUp size={12} className="text-[var(--accent-text)]" /> : <ArrowDown size={12} className="text-[var(--accent-text)]" />)
                      : c.sortable && <ChevronsUpDown size={12} className="opacity-0 group-hover:opacity-60" />}
                  </span>
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {skeleton && Array.from({ length: SKELETON_ROWS }, (_, i) => (
            <tr key={i}>
              {columns.map((c, ci) => (
                <td key={c.key} className="h-[var(--row-h)] border-b border-[var(--divider)] px-3">
                  <Skeleton className="h-3" style={{ width: SKELETON_WIDTH[(i + ci) % SKELETON_WIDTH.length], marginLeft: c.align === "right" ? "auto" : undefined }} />
                </td>
              ))}
            </tr>
          ))}
          {rows.map((r, i) => {
            const k = rowKey(r, i);
            const selected = selectedKey === k;
            return (
              <tr key={k} onClick={onRowClick ? () => onRowClick(r) : undefined} tabIndex={onRowClick ? 0 : undefined}
                onKeyDown={onRowClick ? (e) => { if (e.target === e.currentTarget && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); onRowClick(r); } } : undefined}
                className={cx("group/row", onRowClick ? "cursor-pointer hover:bg-[var(--hover)]" : "hover:bg-[var(--zebra)]", zebra && "even:bg-[var(--zebra)]",
                  selected && "bg-[var(--selected)] shadow-[inset_2px_0_0_var(--accent)]", rowClassName?.(r))}>
                {columns.map((c) => (
                  <td key={c.key} className={cx("h-[var(--row-h)] truncate border-b border-[var(--divider)] px-3 py-1", align(c.align), c.className)}>{c.cell(r, i)}</td>
                ))}
              </tr>
            );
          })}
        </tbody>
      </table>
      {!loading && error ? <div className="px-3 py-6 text-[var(--err)]">{error}</div> : null}
      {!loading && !error && rows.length === 0 && empty}
    </div>
  );
}
