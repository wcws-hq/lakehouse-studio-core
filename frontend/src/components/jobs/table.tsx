// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useMemo, useRef, useState, useSyncExternalStore, type ReactNode } from "react";
import { ArrowDownWideNarrow, ArrowUpDown, ArrowUpNarrowWide, Check, ChevronLeft, ChevronRight, Columns3 } from "lucide-react";
import { Button, IconButton, Popover, Skeleton } from "@/components/shell";
import { cx } from "./ui";
import { ErrorBox } from "./extra";

// ------------------------------------------------------------------ persisted state

const listeners = new Map<string, Set<() => void>>();

function subscribe(key: string, cb: () => void) {
  let set = listeners.get(key);
  if (!set) { set = new Set(); listeners.set(key, set); }
  set.add(cb);
  const onStorage = (e: StorageEvent) => { if (e.key === key) cb(); };
  window.addEventListener("storage", onStorage);
  return () => { set.delete(cb); window.removeEventListener("storage", onStorage); };
}

/** Values localStorage refused (blocked or full): kept for this page view so the control still responds. */
const unsaved = new Map<string, string>();

function readRaw(key: string): string | null {
  const held = unsaved.get(key);
  if (held !== undefined) return held;
  try { return window.localStorage.getItem(key); } catch { return null; }
}

function writeRaw(key: string, raw: string) {
  try { window.localStorage.setItem(key, raw); unsaved.delete(key); } catch { unsaved.set(key, raw); }
}

/** `useState` that survives reloads through localStorage. Renders `initial` on the server and until the stored value is read. */
export function useStoredState<T>(key: string, initial: T): [T, (next: T | ((prev: T) => T)) => void] {
  const raw = useSyncExternalStore(
    (cb) => subscribe(key, cb),
    () => readRaw(key),
    () => null,
  );
  const value = useMemo(() => {
    if (raw == null) return initial;
    try { return JSON.parse(raw) as T; } catch { return initial; }
  }, [raw, initial]);
  const set = useCallback((next: T | ((prev: T) => T)) => {
    const cur = readRaw(key);
    let prev = initial;
    if (cur != null) { try { prev = JSON.parse(cur) as T; } catch { prev = initial; } }
    const v = typeof next === "function" ? (next as (p: T) => T)(prev) : next;
    writeRaw(key, JSON.stringify(v));
    listeners.get(key)?.forEach((cb) => cb());
  }, [key, initial]);
  return [value, set];
}

// ------------------------------------------------------------------ data grid

export type GridColumn<T> = {
  id: string;
  label: string;
  /** Default share of the row; columns scale together to fill the table. */
  width: number;
  minWidth?: number;
  align?: "left" | "right";
  sortable?: boolean;
  /** Shown unless the user hid it in the column chooser (default true). */
  defaultVisible?: boolean;
  /** Cannot be hidden. */
  required?: boolean;
  /** Short explanation shown as a tooltip on an info marker next to the header. */
  info?: string;
  cell: (row: T) => ReactNode;
};

export type GridSort = { id: string; dir: "asc" | "desc" };

type GridConfig = { visible: string[] | null; widths: Record<string, number> };
const GRID_DEFAULT: GridConfig = { visible: null, widths: {} };

const LEADING_PX = 32;
const TRAILING_PX = 40;

function SkeletonRows({ count, cols, rowHeight, leading, trailing }: { count: number; cols: number; rowHeight: number; leading: boolean; trailing: boolean }) {
  return (
    <div aria-busy="true" aria-label="Loading">
      {Array.from({ length: count }, (_, r) => (
        <div key={r} className="border-b border-[var(--divider)]" style={{ height: rowHeight }}>
          <div className="flex h-full items-center">
            {leading && <div style={{ width: LEADING_PX }} />}
            {Array.from({ length: cols }, (_, c) => (
              <div key={c} className="flex-1 px-2"><Skeleton className="h-3" style={{ width: `${45 + ((r * 7 + c * 13) % 5) * 11}%` }} /></div>
            ))}
            {trailing && <div style={{ width: TRAILING_PX }} />}
          </div>
        </div>
      ))}
    </div>
  );
}

function ColumnChooser<T>({ columns, visible, onToggle }: { columns: GridColumn<T>[]; visible: Set<string>; onToggle: (id: string) => void }) {
  const [open, setOpen] = useState(false);
  const anchor = useRef<HTMLSpanElement>(null);
  const close = useCallback(() => setOpen(false), []);
  return (
    <>
      <span ref={anchor} className="inline-flex">
        <IconButton label="Customize columns" icon={<Columns3 />} size="sm" active={open} onClick={() => setOpen((o) => !o)} aria-haspopup="menu" aria-expanded={open} />
      </span>
      <Popover anchorRef={anchor} open={open} onClose={close} align="end" className="min-w-[220px] p-1">
        <div role="menu" aria-label="Columns">
          {columns.map((c) => (
            <button key={c.id} type="button" role="menuitemcheckbox" aria-checked={visible.has(c.id)} disabled={c.required} onClick={() => onToggle(c.id)}
              className="flex h-8 w-full cursor-pointer items-center gap-2 rounded-md px-3 text-left hover:bg-[var(--hover)] disabled:cursor-default disabled:opacity-60 disabled:hover:bg-transparent">
              <span className="flex w-4 text-[var(--accent-text)]">{visible.has(c.id) && <Check size={16} />}</span>
              {c.label}
            </button>
          ))}
        </div>
      </Popover>
    </>
  );
}

function SortMark({ active, dir }: { active: boolean; dir: "asc" | "desc" }) {
  if (!active) return <ArrowUpDown size={14} className="text-[var(--faint)] opacity-0 group-hover:opacity-100" aria-hidden />;
  return dir === "asc" ? <ArrowUpNarrowWide size={14} className="text-[var(--accent-text)]" aria-hidden /> : <ArrowDownWideNarrow size={14} className="text-[var(--accent-text)]" aria-hidden />;
}

/**
 * Table with resizable columns, a column chooser, sortable headers, skeleton loading and Previous/Next paging.
 * Column visibility and widths persist per `storageKey`. `rows === null` means still loading.
 */
export function DataGrid<T>({ storageKey, columns, rows, rowKey, sort, onSort, leading, actions, error, onRetry, empty, rowHeight = 37, pageSize = 25, onRowClick }: {
  storageKey: string;
  columns: GridColumn<T>[];
  rows: T[] | null;
  rowKey: (row: T) => string;
  sort?: GridSort;
  onSort?: (id: string) => void;
  /** Fixed 32px column before the first data column (favorite star). */
  leading?: { cell: (row: T) => ReactNode };
  /** Fixed 40px column after the last data column (row menu). The column chooser sits in its header. */
  actions?: (row: T) => ReactNode;
  error?: string | null;
  onRetry?: () => void;
  empty: ReactNode;
  rowHeight?: number;
  pageSize?: number;
  onRowClick?: (row: T) => void;
}) {
  const [cfg, setCfg] = useStoredState<GridConfig>(`ls.grid.${storageKey}`, GRID_DEFAULT);
  const [drag, setDrag] = useState<{ id: string; widths: Record<string, number> } | null>(null);
  const [page, setPage] = useState(0);
  const head = useRef<HTMLDivElement>(null);

  const visible = useMemo(() => new Set(cfg.visible ?? columns.filter((c) => c.defaultVisible !== false).map((c) => c.id)), [cfg.visible, columns]);
  const shown = columns.filter((c) => visible.has(c.id));
  const width = (c: GridColumn<T>) => drag?.widths[c.id] ?? cfg.widths[c.id] ?? c.width;

  const template = [
    leading ? `${LEADING_PX}px` : null,
    ...shown.map((c) => (drag?.id === c.id ? `${width(c)}px` : `minmax(${c.minWidth ?? 60}px, ${width(c)}fr)`)),
    `${TRAILING_PX}px`,
  ].filter(Boolean).join(" ");

  function toggle(id: string) {
    setCfg((p) => {
      const cur = new Set(p.visible ?? columns.filter((c) => c.defaultVisible !== false).map((c) => c.id));
      if (cur.has(id)) cur.delete(id); else cur.add(id);
      return { ...p, visible: columns.filter((c) => cur.has(c.id)).map((c) => c.id) };
    });
  }

  function measure(): Record<string, number> {
    const out: Record<string, number> = {};
    head.current?.querySelectorAll<HTMLElement>("[data-col]").forEach((el) => { out[el.dataset.col as string] = el.getBoundingClientRect().width; });
    return out;
  }

  function startResize(e: React.PointerEvent, col: GridColumn<T>) {
    e.preventDefault();
    e.stopPropagation();
    const start = measure();
    const startX = e.clientX;
    const min = col.minWidth ?? 60;
    setDrag({ id: col.id, widths: start });
    const move = (ev: PointerEvent) => setDrag({ id: col.id, widths: { ...start, [col.id]: Math.max(min, start[col.id] + ev.clientX - startX) } });
    const up = (ev: PointerEvent) => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      const newW = Math.max(min, start[col.id] + ev.clientX - startX);
      const total = Object.values(start).reduce((a, b) => a + b, 0);
      const rest = total - start[col.id];
      const scale = rest > 0 ? Math.max(0, total - newW) / rest : 1;
      const final = Object.fromEntries(Object.entries(start).map(([id, w]) => [id, id === col.id ? newW : w * scale]));
      setDrag(null);
      setCfg((p) => ({ ...p, widths: { ...p.widths, ...final } }));
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  }

  const total = rows?.length ?? 0;
  const lastPage = Math.max(0, Math.ceil(total / pageSize) - 1);
  const at = Math.min(page, lastPage);
  const slice = rows ? rows.slice(at * pageSize, at * pageSize + pageSize) : [];

  return (
    <div>
      {error && (
        <div className="mb-3 flex items-center gap-3">
          <div className="min-w-0 flex-1"><ErrorBox>{error}</ErrorBox></div>
          {onRetry && <Button onClick={onRetry}>Retry</Button>}
        </div>
      )}
      <div className="overflow-x-auto rounded-lg border border-[var(--divider)] bg-[var(--panel)]">
        <div role="table" className="min-w-full" aria-rowcount={total}>
          <div ref={head} role="row" className="grid h-[37px] items-stretch border-b border-[var(--divider)] font-semibold" style={{ gridTemplateColumns: template }}>
            {leading && <div role="columnheader" />}
            {shown.map((c) => {
              const active = sort?.id === c.id;
              return (
                <div key={c.id} role="columnheader" data-col={c.id} aria-sort={active ? (sort.dir === "asc" ? "ascending" : "descending") : undefined}
                  className={cx("group relative flex min-w-0 items-center px-2", c.align === "right" && "justify-end")}>
                  {c.sortable && onSort ? (
                    <button type="button" onClick={() => onSort(c.id)} className={cx("inline-flex min-w-0 cursor-pointer items-center gap-1.5 truncate font-semibold hover:text-[var(--text)]", active && "text-[var(--text)]")}>
                      <span className="truncate">{c.label}</span><SortMark active={active} dir={sort?.dir ?? "asc"} />
                    </button>
                  ) : (
                    <span className="inline-flex min-w-0 items-center gap-1.5 truncate">
                      <span className="truncate">{c.label}</span>
                      {c.info && <span title={c.info} aria-label={c.info} className="inline-grid size-3.5 shrink-0 place-items-center rounded-full border border-[var(--muted)] text-[9px] font-semibold leading-none text-[var(--muted)]">i</span>}
                    </span>
                  )}
                  <span role="separator" aria-orientation="vertical" aria-label={`Resize ${c.label}`} onPointerDown={(e) => startResize(e, c)}
                    className="absolute -right-1 top-2 z-10 flex h-5 w-2 cursor-col-resize justify-center">
                    <span className="h-5 w-px bg-[var(--divider)] group-hover:bg-[var(--accent)]" />
                  </span>
                </div>
              );
            })}
            <div role="columnheader" className="flex items-center justify-center">
              <ColumnChooser columns={columns} visible={visible} onToggle={toggle} />
            </div>
          </div>

          {rows === null && !error && <SkeletonRows count={Math.min(pageSize, 12)} cols={shown.length} rowHeight={rowHeight} leading={!!leading} trailing />}
          {slice.map((r) => (
            <div key={rowKey(r)} role="row" tabIndex={onRowClick ? 0 : undefined}
              onClick={onRowClick ? () => onRowClick(r) : undefined}
              onKeyDown={onRowClick ? (e) => { if (e.key === "Enter" && e.target === e.currentTarget) onRowClick(r); } : undefined}
              className={cx("grid items-center border-b border-[var(--divider)] transition-colors last:border-b-0 hover:bg-[var(--hover)] focus-visible:bg-[var(--hover)] focus-visible:outline-none", onRowClick && "cursor-pointer")}
              style={{ gridTemplateColumns: template, minHeight: rowHeight }}>
              {leading && <div role="cell" className="flex justify-center">{leading.cell(r)}</div>}
              {shown.map((c) => (
                <div key={c.id} role="cell" className={cx("flex min-w-0 items-center px-2 py-1", c.align === "right" && "justify-end text-right")}>
                  <div className="min-w-0 max-w-full truncate">{c.cell(r)}</div>
                </div>
              ))}
              <div role="cell" className="flex justify-center" onClick={(e) => e.stopPropagation()}>{actions?.(r)}</div>
            </div>
          ))}
        </div>
        {rows !== null && rows.length === 0 && !error && empty}
      </div>
      {rows !== null && rows.length > 0 && (
        <div className="flex items-center justify-between gap-4 px-1 py-3 text-[12px] text-[var(--muted)]">
          <span className="tnum">{total === 1 ? "1 row" : `${at * pageSize + 1}-${Math.min(total, at * pageSize + pageSize)} of ${total} rows`}</span>
          <span className="flex items-center gap-1">
            <Button size="sm" variant="ghost" disabled={at === 0} onClick={() => setPage(at - 1)} icon={<ChevronLeft />}>Previous</Button>
            <Button size="sm" variant="ghost" disabled={at >= lastPage} onClick={() => setPage(at + 1)} iconRight={<ChevronRight />}>Next</Button>
          </span>
        </div>
      )}
    </div>
  );
}
