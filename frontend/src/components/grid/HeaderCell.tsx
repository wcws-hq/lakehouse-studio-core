// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, type CSSProperties, type MouseEvent, type TouchEvent } from "react";
import { ArrowDown, ArrowUp, ChevronDown, Filter } from "lucide-react";
import { Menu, cx, type MenuEntry } from "@/components/shell";
import { ColumnGlyph } from "./ColumnGlyph";
import { KIND_TYPE } from "./kinds";
import type { LayoutColumn } from "./layout";

export type SortInfo = { desc: boolean; /** 1-based position among the sorted columns, 0 when it is the only one. */ order: number };

/** What a header can do to its column. All indexes are source column indexes. */
export type HeaderActions = {
  toggleSort(col: number, multi: boolean): void;
  setSort(col: number, desc: boolean, multi: boolean): void;
  clearSort(col: number): void;
  pin(col: number, side: "start" | "end" | null): void;
  hide(col: number): void;
  fit(col: number): void;
  openFilter(col: number, anchor: HTMLElement): void;
  startResize(col: number, event: MouseEvent | TouchEvent): void;
  selectColumn(col: number): void;
  copyColumn(col: number): void;
  copyName(col: number): void;
};

type Props = { col: LayoutColumn; name: string; type?: string; sort: SortInfo | undefined; filtered: boolean; actions: HeaderActions };

export function HeaderCell({ col, name, type, sort, filtered, actions }: Props) {
  const el = useRef<HTMLDivElement>(null);
  const i = col.src;
  const style: CSSProperties = col.pin === "start" ? { width: col.width, left: col.offset } : col.pin === "end" ? { width: col.width, right: col.offset } : { width: col.width };
  const items: MenuEntry[] = [
    { label: "Sort ascending", onSelect: () => actions.setSort(i, false, false) },
    { label: "Sort descending", onSelect: () => actions.setSort(i, true, false) },
    ...(sort ? [{ label: "Clear sort", onSelect: () => actions.clearSort(i) }] : []),
    { type: "separator" },
    { label: filtered ? "Edit filter" : "Filter", onSelect: () => el.current && actions.openFilter(i, el.current) },
    { type: "separator" },
    ...(col.pin !== "start" ? [{ label: "Pin left", onSelect: () => actions.pin(i, "start") }] : []),
    ...(col.pin !== "end" ? [{ label: "Pin right", onSelect: () => actions.pin(i, "end") }] : []),
    ...(col.pin ? [{ label: "Unpin", onSelect: () => actions.pin(i, null) }] : []),
    { label: "Fit width", onSelect: () => actions.fit(i) },
    { label: "Hide column", onSelect: () => actions.hide(i) },
    { type: "separator" },
    { label: "Select column", onSelect: () => actions.selectColumn(i) },
    { label: "Copy column values", onSelect: () => actions.copyColumn(i) },
    { label: "Copy column name", onSelect: () => actions.copyName(i) },
  ];
  return (
    <div ref={el} role="columnheader" aria-sort={sort ? (sort.desc ? "descending" : "ascending") : "none"} data-pin={col.pin ?? undefined} data-edge={col.edge ? col.pin ?? undefined : undefined}
      title={`${name}${type ? ` (${type})` : ""}. Click to sort, Shift+click to add a sort.`} className="dg-head-cell" style={style}
      onClick={(e) => actions.toggleSort(i, e.shiftKey)}>
      <ColumnGlyph type={type ?? KIND_TYPE[col.kind]} />
      <span className={cx("min-w-0 flex-1 truncate", col.kind === "number" && "text-right")}>{name}</span>
      {sort && (
        <span className="flex shrink-0 items-center gap-0.5 text-[var(--accent-text)]" aria-hidden>
          {sort.desc ? <ArrowDown size={12} /> : <ArrowUp size={12} />}
          {sort.order > 0 && <span className="text-[11px]">{sort.order}</span>}
        </span>
      )}
      {filtered && (
        <button type="button" aria-label={`Edit filter on ${name}`} title="Edit filter" className="flex shrink-0 text-[var(--accent-text)]"
          onClick={(e) => { e.stopPropagation(); if (el.current) actions.openFilter(i, el.current); }}>
          <Filter size={12} />
        </button>
      )}
      <span className="shrink-0" onClick={(e) => e.stopPropagation()}>
        <Menu align="end" items={items} trigger={
          <button type="button" aria-label={`${name} options`} className="dg-head-menu grid size-5 place-items-center rounded text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]"><ChevronDown size={14} /></button>} />
      </span>
      <div className="dg-resize" role="separator" aria-orientation="vertical" aria-label={`Resize ${name}`} onClick={(e) => e.stopPropagation()}
        onMouseDown={(e) => { e.stopPropagation(); actions.startResize(i, e); }} onTouchStart={(e) => { e.stopPropagation(); actions.startResize(i, e); }}
        onDoubleClick={(e) => { e.stopPropagation(); actions.fit(i); }} />
    </div>
  );
}
