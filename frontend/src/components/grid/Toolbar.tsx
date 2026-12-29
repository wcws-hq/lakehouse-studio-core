// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState, type ReactNode, type RefObject } from "react";
import { Columns3, Filter, RotateCcw } from "lucide-react";
import { Badge, Button, IconButton, Popover, SearchInput, cx } from "@/components/shell";
import { ColumnGlyph } from "./ColumnGlyph";
import { KIND_TYPE, type ColumnKind } from "./kinds";

export type ColumnToggle = { src: number; name: string; type?: string; kind: ColumnKind; visible: boolean };

type Props = {
  query: string;
  onQuery: (q: string) => void;
  filterCount: number;
  filtersButton: RefObject<HTMLButtonElement | null>;
  onOpenFilters: () => void;
  columns: ColumnToggle[];
  onToggleColumn: (src: number, visible: boolean) => void;
  onShowAll: () => void;
  canReset: boolean;
  onReset: () => void;
  /** The shared Download menu (`ExportMenu`), built by the grid because it knows the rows on screen. */
  download: ReactNode;
};

/** Search, filters, column list and export for the grid below. */
export function Toolbar({ query, onQuery, filterCount, filtersButton, onOpenFilters, columns, onToggleColumn, onShowAll, canReset, onReset, download }: Props) {
  const columnsButton = useRef<HTMLButtonElement>(null);
  const [columnsOpen, setColumnsOpen] = useState(false);
  const hidden = columns.filter((c) => !c.visible).length;
  return (
    <div className="flex h-11 shrink-0 items-center gap-2 border-b border-[var(--divider)] bg-[var(--surface-1)] px-3">
      <SearchInput value={query} onValueChange={onQuery} placeholder="Search all cells" aria-label="Search all cells" wrapperClassName="h-7! w-[240px]" />
      <Button ref={filtersButton} size="sm" variant="ghost" icon={<Filter />} className={cx(filterCount > 0 && "bg-[var(--accent-bg)] text-[var(--accent-text)]")} onClick={onOpenFilters}>
        Filters
        {filterCount > 0 && <Badge tone="info" className="h-4! px-1.5! text-[11px]!">{filterCount}</Badge>}
      </Button>
      <IconButton ref={columnsButton} label={hidden > 0 ? `Columns (${hidden} hidden)` : "Show or hide columns"} icon={<Columns3 />} size="sm" active={hidden > 0 || columnsOpen} onClick={() => setColumnsOpen((o) => !o)} />
      <div className="ml-auto flex items-center gap-1">
        {download}
        <IconButton label="Reset sort, filters, pins and widths" icon={<RotateCcw />} size="sm" disabled={!canReset} onClick={onReset} />
      </div>
      <Popover anchorRef={columnsButton} open={columnsOpen} onClose={() => setColumnsOpen(false)} align="start" className="max-h-[360px] w-[260px] overflow-auto py-1" role="dialog" label="Show or hide columns">
        {hidden > 0 && <button type="button" onClick={onShowAll} className="h-8 w-full px-3 text-left text-[var(--link)] hover:bg-[var(--hover)]">Show all columns</button>}
        {columns.map((c) => (
          <label key={c.src} className="flex h-8 cursor-pointer items-center gap-2 px-3 hover:bg-[var(--hover)]">
            <input type="checkbox" className="accent-[var(--accent)]" checked={c.visible} onChange={(e) => onToggleColumn(c.src, e.target.checked)} />
            <ColumnGlyph type={c.type ?? KIND_TYPE[c.kind]} /><span className="truncate">{c.name}</span>
          </label>
        ))}
      </Popover>
    </div>
  );
}
