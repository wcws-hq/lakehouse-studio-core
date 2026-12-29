// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState, type ReactNode } from "react";
import { Check, ChevronDown, CircleX, Search } from "lucide-react";
import { Popover, cx } from "@/components/shell";
import { KindIcon, type BrowserKind } from "./BrowserShared";

export type Filters = { q: string; kind: string; owners: string[]; modified: string; recursive: boolean };
export const NO_FILTERS: Filters = { q: "", kind: "", owners: [], modified: "", recursive: false };

export const MODIFIED_MS: Record<string, number> = { day: 86_400_000, week: 7 * 86_400_000, month: 30 * 86_400_000 };

const MODIFIED_OPTIONS = [
  { value: "", label: "Anytime" },
  { value: "day", label: "Within 24 hours" },
  { value: "week", label: "Within 7 days" },
  { value: "month", label: "Within 30 days" },
];
const TYPE_OPTIONS: { value: BrowserKind; label: string }[] = [
  { value: "notebook", label: "Notebooks" },
  { value: "file", label: "Files" },
  { value: "query", label: "Queries" },
  { value: "alert", label: "Alerts" },
  { value: "dashboard", label: "Dashboards" },
  { value: "prep", label: "Visual data prep" },
  { value: "folder", label: "Folders" },
];

/** Popover filter trigger shared by the workspace browser and Recents. A set filter shows its summary in the accent tint with a clear button. */
export function FilterButton({ name, summary, onClear, children, width = 240 }: {
  name: string; summary: string | null; onClear: () => void; width?: number; children: (close: () => void) => ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const anchor = useRef<HTMLSpanElement>(null);
  return (
    <>
      <span ref={anchor} className="inline-flex">
        <button type="button" aria-haspopup="listbox" aria-expanded={open} onClick={() => setOpen((o) => !o)}
          className={cx("inline-flex h-8 cursor-pointer items-center gap-2 rounded border pl-3 pr-2 text-[13px] transition-[border-color,background-color,box-shadow]",
            summary || open
              ? "border-[var(--accent-line)] bg-[var(--accent-bg)] text-[var(--accent-text)] shadow-[0_0_16px_-8px_var(--accent)]"
              : "border-[var(--control-border)] bg-[var(--surface-2)] text-[var(--text)] hover:border-[var(--muted)]")}>
          <span>{summary ? `${name}: ${summary}` : name}</span>
          {summary && (
            <span role="button" tabIndex={0} aria-label={`Clear ${name} filter`} className="flex rounded-full opacity-80 hover:opacity-100"
              onClick={(e) => { e.stopPropagation(); onClear(); }}
              onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); e.stopPropagation(); onClear(); } }}>
              <CircleX size={14} />
            </span>
          )}
          <ChevronDown size={16} className={summary || open ? "" : "text-[var(--muted)]"} />
        </button>
      </span>
      <Popover anchorRef={anchor} open={open} onClose={() => setOpen(false)} className="max-h-[388px] overflow-auto p-1" style={{ width }}>
        {children(() => setOpen(false))}
      </Popover>
    </>
  );
}

export const FILTER_OPTION = "flex h-8 w-full cursor-pointer items-center gap-2 rounded-md px-2 text-left text-[13px] hover:bg-[var(--hover)] focus-visible:bg-[var(--hover)] focus-visible:outline-none";

/** Checkbox square drawn inside a multi-select option row. */
export function FilterCheck({ on }: { on: boolean }) {
  return (
    <span className={cx("flex size-4 shrink-0 items-center justify-center rounded border", on ? "border-[var(--accent)] bg-[var(--accent)] text-[var(--accent-fg)]" : "border-[var(--control-border)]")}>
      {on && <Check size={12} strokeWidth={3} />}
    </span>
  );
}

export function FilterBar({ filters, owners, onChange, children }: { filters: Filters; owners: string[]; onChange: (f: Filters) => void; children: ReactNode }) {
  const [ownerQuery, setOwnerQuery] = useState("");
  const set = (patch: Partial<Filters>) => onChange({ ...filters, ...patch });
  const active = filters.q !== "" || filters.kind !== "" || filters.owners.length > 0 || filters.modified !== "" || filters.recursive;
  const shownOwners = owners.filter((o) => o.toLowerCase().includes(ownerQuery.trim().toLowerCase()));

  return (
    <div className="flex flex-wrap items-center gap-2 pb-1 pt-3">
      {children}
      <FilterButton name="Type" summary={TYPE_OPTIONS.find((o) => o.value === filters.kind)?.label ?? null} onClear={() => set({ kind: "" })}>
        {(close) => TYPE_OPTIONS.map((o) => (
          <button key={o.value} type="button" role="option" aria-selected={filters.kind === o.value} className={cx(FILTER_OPTION, filters.kind === o.value && "bg-[var(--hover)] text-[var(--accent-text)]")}
            onClick={() => { set({ kind: filters.kind === o.value ? "" : o.value }); close(); }}>
            <span className="flex w-5 justify-center"><KindIcon kind={o.value} size={14} /></span>
            <span className="flex-1">{o.label}</span>
            {filters.kind === o.value && <Check size={14} />}
          </button>
        ))}
      </FilterButton>
      <FilterButton name="Owner" summary={filters.owners.length === 0 ? null : filters.owners.length === 1 ? filters.owners[0] : `${filters.owners.length} selected`} onClear={() => set({ owners: [] })}>
        {() => (
          <div className="p-1">
            <label className="flex h-8 items-center gap-2 rounded border border-[var(--control-border)] bg-[var(--surface-2)] px-2 focus-within:border-[var(--accent)] focus-within:shadow-[0_0_0_3px_var(--ring)]">
              <Search size={16} className="shrink-0 text-[var(--muted)]" />
              <input autoFocus value={ownerQuery} onChange={(e) => setOwnerQuery(e.target.value)} placeholder="Search owners" aria-label="Search owners"
                className="min-w-0 flex-1 bg-transparent outline-none placeholder:text-[var(--faint)]" />
            </label>
            <div className="mt-1">
              {shownOwners.map((o) => {
                const on = filters.owners.includes(o);
                return (
                  <button key={o} type="button" role="option" aria-selected={on} className={FILTER_OPTION}
                    onClick={() => set({ owners: on ? filters.owners.filter((x) => x !== o) : [...filters.owners, o] })}>
                    <FilterCheck on={on} />
                    <span className="truncate">{o}</span>
                  </button>
                );
              })}
              {shownOwners.length === 0 && <div className="px-2 py-1.5 text-[var(--muted)]">No owners found</div>}
            </div>
          </div>
        )}
      </FilterButton>
      <FilterButton name="Last modified" summary={filters.modified ? MODIFIED_OPTIONS.find((o) => o.value === filters.modified)?.label ?? null : null} onClear={() => set({ modified: "" })} width={200}>
        {(close) => MODIFIED_OPTIONS.map((o) => (
          <button key={o.value} type="button" role="option" aria-selected={filters.modified === o.value} className={cx(FILTER_OPTION, filters.modified === o.value && "text-[var(--accent-text)]")}
            onClick={() => { set({ modified: o.value }); close(); }}>
            <span className="flex w-4 justify-center">{filters.modified === o.value && <Check size={14} />}</span>
            <span className="flex-1">{o.label}</span>
          </button>
        ))}
      </FilterButton>
      {active && (
        <>
          <label className="ml-1 flex cursor-pointer items-center gap-2">
            <button type="button" role="switch" aria-checked={filters.recursive} onClick={() => set({ recursive: !filters.recursive })}
              className={cx("relative h-4 w-7 shrink-0 cursor-pointer rounded-full border transition-colors", filters.recursive ? "border-[var(--accent)] bg-[var(--accent)]" : "border-[var(--control-border)] bg-[var(--surface-2)]")}>
              <span className={cx("absolute top-1/2 size-3 -translate-y-1/2 rounded-full transition-all", filters.recursive ? "left-[13px] bg-[var(--accent-fg)]" : "left-0.5 bg-[var(--muted)]")} />
            </button>
            <span>Include subfolders</span>
          </label>
          <button type="button" className="cursor-pointer text-[var(--link)] hover:underline" onClick={() => onChange(NO_FILTERS)}>Reset filters</button>
        </>
      )}
    </div>
  );
}
