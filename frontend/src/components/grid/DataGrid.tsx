// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import "./grid.css";
import { useDeferredValue, useEffect, useImperativeHandle, useMemo, useRef, useState } from "react";
import { TriangleAlert } from "lucide-react";
import { useTable, type ColumnDef, type FilterFn } from "@tanstack/react-table";
import { Badge, Button, EmptyState, Spinner, cx } from "@/components/shell";
import { ExportMenu } from "@/components/export";
import { fitWidth } from "./fit";
import { displayText, plainText, rowCountLabel } from "./format";
import type { SortInfo, HeaderActions } from "./HeaderCell";
import { FiltersPopover, type FilterRow } from "./FiltersPopover";
import { typeKind, valueKind, type ColumnKind } from "./kinds";
import { buildLayout, gridFeatures, MAX_COL, MIN_COL, type GridFeatures, type TableRow } from "./layout";
import { compileFilter, defaultFilter, filterRows, sortRows, type CellAt, type ColumnFilterValue, type FilterPlan, type SortSpec } from "./model";
import { Toolbar, type ColumnToggle } from "./Toolbar";
import type { DataGridProps, GridColumn, GridHandle } from "./types";
import Viewport from "./Viewport";

const NO_ROWS: TableRow[] = [];
const FIT_SAMPLE = 300;

/**
 * Rows are filtered and sorted outside the table (model.ts), so the table never evaluates this.
 * It exists so filter values live in table state: it keeps every value, even a half-typed one, until the user removes it.
 */
const keepFilter: FilterFn<GridFeatures, TableRow> = Object.assign(() => true, { autoRemove: (value: unknown) => value === undefined });

function sameColumns(a: readonly GridColumn[], b: readonly GridColumn[]): boolean {
  return a.length === b.length && a.every((c, i) => c.name === b[i].name && c.type === b[i].type);
}

/**
 * Dense, virtualized data grid for query results: only the visible rows and columns are in the DOM, so 100k rows by dozens of
 * columns scroll without work proportional to the data. Sort, filter, resize, pin, hide, select, copy and CSV export are built in.
 */
export default function DataGrid(props: DataGridProps) {
  // a result with other columns is a different grid: drop sorts, filters and widths that name the old ones
  const [held, setHeld] = useState(props.columns);
  const same = sameColumns(held, props.columns);
  if (!same) setHeld(props.columns);
  const columns = same ? held : props.columns;
  return <GridCore key={columns.map((c) => `${c.name}\u0000${c.type ?? ""}`).join("\u0001")} {...props} columns={columns} />;
}

function GridCore({ columns, rows, maxHeight, truncated, toolbar = true, download, footer = true, onViewChange, ref }: DataGridProps) {
  const at = useMemo<CellAt>(() => (r, c) => rows[r][c], [rows]);
  const kinds = useMemo<ColumnKind[]>(() => columns.map((c, i) => {
    if (c.type) return typeKind(c.type);
    for (let r = 0; r < Math.min(rows.length, 200); r++) {
      const v = at(r, i);
      if (v !== null && v !== undefined) return valueKind(v);
    }
    return "text";
  }), [columns, rows, at]);
  const widths = useMemo(() => columns.map((c, i) => {
    const sample: string[] = [];
    for (let r = 0; r < Math.min(rows.length, 100); r++) {
      const v = at(r, i);
      if (v !== null && v !== undefined) sample.push(displayText(v, kinds[i]));
    }
    return fitWidth(c.name, sample, { min: 90, max: 420 });
  }), [columns, rows, at, kinds]);

  const defs = useMemo<ColumnDef<GridFeatures, TableRow>[]>(() => columns.map((c, i) => ({
    id: String(i), header: c.name, size: widths[i], minSize: MIN_COL, maxSize: MAX_COL, filterFn: keepFilter,
    // the table needs an accessor to treat the column as sortable and filterable; values are read by model.ts, not here
    accessorFn: () => null,
  })), [columns, widths]);

  const table = useTable({
    features: gridFeatures, columns: defs, data: NO_ROWS, manualSorting: true, manualFiltering: true,
    sortDescFirst: false, enableMultiSort: true, columnResizeMode: "onChange",
  });
  const { sorting, columnFilters, columnVisibility, columnPinning, columnSizing } = table.state;

  const [query, setQuery] = useState("");
  const dSorting = useDeferredValue(sorting);
  const dFilters = useDeferredValue(columnFilters);
  const dQuery = useDeferredValue(query);
  const busy = sorting !== dSorting || columnFilters !== dFilters || query !== dQuery;

  const visibleSrc = useMemo(() => columns.map((_, i) => i).filter((i) => columnVisibility[String(i)] !== false), [columns, columnVisibility]);
  const plan = useMemo<FilterPlan>(() => {
    const out: FilterPlan = [];
    for (const f of dFilters) {
      const col = Number(f.id);
      const test = compileFilter(f.value as ColumnFilterValue, kinds[col]);
      if (test) out.push({ col, test });
    }
    return out;
  }, [dFilters, kinds]);
  const filtered = useMemo(() => filterRows(rows.length, at, plan, dQuery, visibleSrc), [rows.length, at, plan, dQuery, visibleSrc]);
  const viewIdx = useMemo(() => {
    if (dSorting.length === 0) return filtered;
    const specs: SortSpec[] = dSorting.map((s) => ({ col: Number(s.id), desc: s.desc }));
    const base = filtered ?? Uint32Array.from({ length: rows.length }, (_, i) => i);
    return sortRows(base, at, specs, kinds);
  }, [dSorting, filtered, rows.length, at, kinds]);
  const count = viewIdx ? viewIdx.length : rows.length;
  const viewKey = useMemo(() => JSON.stringify([dSorting, dFilters, dQuery]), [dSorting, dFilters, dQuery]);

  const gutter = Math.max(44, String(Math.max(count, 1)).length * 8 + 24);
  // eslint-disable-next-line react-hooks/exhaustive-deps -- `table` is a fresh wrapper each render; its column layout is exactly these state slices
  const layout = useMemo(() => buildLayout(table, kinds, gutter), [kinds, gutter, columnSizing, columnPinning, columnVisibility]);

  const lastCounts = useRef<string>("");
  useEffect(() => {
    const key = `${rows.length}/${count}`;
    if (lastCounts.current === key) return;
    lastCounts.current = key;
    onViewChange?.({ total: rows.length, shown: count });
  }, [rows.length, count, onViewChange]);

  const sorts = useMemo(() => new Map<number, SortInfo>(sorting.map((s, i) => [Number(s.id), { desc: s.desc, order: sorting.length > 1 ? i + 1 : 0 }])), [sorting]);
  const filterRowsState = useMemo<FilterRow[]>(() => columnFilters.map((f) => ({ col: Number(f.id), value: f.value as ColumnFilterValue })), [columnFilters]);
  // columns whose filter is complete: those are the ones hiding rows
  const readyCols = useMemo(() => columnFilters.filter((f) => compileFilter(f.value as ColumnFilterValue, kinds[Number(f.id)])).map((f) => Number(f.id)), [columnFilters, kinds]);
  const filteredCols = useMemo(() => new Set(readyCols), [readyCols]);

  const [filtersOpen, setFiltersOpen] = useState(false);
  const filtersButton = useRef<HTMLButtonElement>(null);
  const filterAnchor = useRef<HTMLElement | null>(null);

  const column = (src: number) => table.getColumn(String(src))!;
  const setFilter = (src: number, value: ColumnFilterValue | undefined) => column(src).setFilterValue(value);
  const clearFilters = () => table.resetColumnFilters(true);

  const actions: Pick<HeaderActions, "toggleSort" | "setSort" | "clearSort" | "pin" | "hide" | "fit" | "openFilter" | "startResize"> = {
    toggleSort: (src, multi) => column(src).toggleSorting(undefined, multi),
    setSort: (src, desc, multi) => column(src).toggleSorting(desc, multi),
    clearSort: (src) => table.setSorting((old) => old.filter((s) => s.id !== String(src))),
    pin: (src, side) => column(src).pin(side ?? false),
    hide: (src) => column(src).toggleVisibility(false),
    fit: (src) => {
      const texts: string[] = [];
      for (let r = 0; r < Math.min(count, FIT_SAMPLE); r++) {
        const v = at(viewIdx ? viewIdx[r] : r, src);
        if (v !== null && v !== undefined) texts.push(displayText(v, kinds[src]));
      }
      const width = fitWidth(columns[src].name, texts);
      table.setColumnSizing((old) => ({ ...old, [String(src)]: width }));
    },
    openFilter: (src, anchor) => {
      if (!column(src).getIsFiltered()) setFilter(src, defaultFilter(kinds[src]));
      filterAnchor.current = anchor;
      setFiltersOpen(true);
    },
    startResize: (src, event) => table.getFlatHeaders().find((h) => h.column.id === String(src))?.getResizeHandler()(event),
  };

  const filterBy = (src: number, value: unknown) => {
    const kind = kinds[src];
    if (kind === "boolean") setFilter(src, { op: value === true || value === "true" ? "true" : "false", value: "", value2: "" });
    else setFilter(src, { op: "eq", value: kind === "date" ? displayText(value, "date") : plainText(value), value2: "" });
  };

  const view = () => {
    const cols = layout.all;
    const out: unknown[][] = new Array(count);
    for (let r = 0; r < count; r++) {
      const src = viewIdx ? viewIdx[r] : r;
      out[r] = cols.map((c) => at(src, c.src));
    }
    return { columns: cols.map((c) => columns[c.src]), rows: out };
  };

  const resetView = () => {
    table.resetSorting(true);
    table.resetColumnFilters(true);
    table.resetColumnVisibility(true);
    table.resetColumnPinning(true);
    table.resetColumnSizing(true);
    setQuery("");
  };
  useImperativeHandle(ref, (): GridHandle => ({ view, resetView }));

  const toggles: ColumnToggle[] = columns.map((c, i) => ({ src: i, name: c.name, type: c.type, kind: kinds[i], visible: columnVisibility[String(i)] !== false }));
  const canReset = sorting.length > 0 || columnFilters.length > 0 || query !== "" || toggles.some((t) => !t.visible) || columnPinning.start?.length || columnPinning.end?.length || Object.keys(columnSizing).length > 0;
  const fit = maxHeight !== undefined;

  return (
    <div className={cx("relative flex min-h-0 flex-col", !fit && "h-full")} style={fit ? { maxHeight } : undefined}>
      {toolbar && (
        <Toolbar query={query} onQuery={setQuery} filterCount={readyCols.length} filtersButton={filtersButton} onOpenFilters={() => { filterAnchor.current = filtersButton.current; setFiltersOpen((o) => !o); }}
          columns={toggles} onToggleColumn={(src, visible) => column(src).toggleVisibility(visible)} onShowAll={() => table.resetColumnVisibility(true)}
          canReset={!!canReset} onReset={resetView}
          download={download === false ? null : <ExportMenu frame={view} fileName={download?.fileName ?? "results"} full={download?.full} />} />
      )}
      <Viewport key={viewKey} layout={layout} columns={columns} at={at} viewIdx={viewIdx} count={count} sorts={sorts} filtered={filteredCols} actions={actions} fit={fit} busy={busy}
        empty={rows.length === 0
          ? <EmptyState compact art="data" title="No rows" description="This result has no rows to show." />
          : <EmptyState compact art="search" title="No rows match" description="Nothing fits the search or filters." action={<Button size="sm" onClick={() => { clearFilters(); setQuery(""); }}>Clear search and filters</Button>} />}
        onFilterValue={filterBy} />
      {footer && (
        <div className="flex h-9 shrink-0 items-center gap-3 border-t border-[var(--divider)] bg-[var(--surface-1)] px-3 text-[12px] text-[var(--muted)]">
          <span className="tnum">{rowCountLabel({ shown: count, total: rows.length })}</span>
          {busy && <span className="inline-flex items-center gap-1.5"><Spinner size={12} />Updating</span>}
          {truncated && <Badge tone="warn" icon={<TriangleAlert />}>{typeof truncated === "string" ? truncated : "Result truncated, more rows exist"}</Badge>}
        </div>
      )}
      <FiltersPopover anchorRef={filterAnchor} open={filtersOpen} onClose={() => setFiltersOpen(false)} columns={columns} kinds={kinds} filters={filterRowsState} onChange={setFilter} onClearAll={clearFilters} />
    </div>
  );
}
