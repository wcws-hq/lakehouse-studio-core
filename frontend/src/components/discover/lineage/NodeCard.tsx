// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ChevronLeft, ChevronRight, MoreHorizontal, Plus, User } from "lucide-react";
import { Badge, IconButton, IconTile, cx, hueColor } from "@/components/shell";
import { TYPE_HUE } from "../bits";
import { COUNT_H, GAP, HEADER_H, BODY_PAD, NODE_W, PAGER_H, PAGE_ROWS, ROW_H, SEARCH_H, visibleColumns, type CardState } from "./layout";
import { KIND_ICON, ColumnTypeIcon } from "./TypeIcon";
import { KIND_LABEL, type LineageNode } from "./types";

export const HANDLE_Y = 28;

export default function NodeCard({ node, x, y, state, onState, focusCols, selectedColumn, dimmed, selected, isFocus, hiddenUp, hiddenDown, onExpand, onSelectColumn, onOpen }: {
  node: LineageNode; x: number; y: number; state: CardState; onState: (s: CardState) => void; focusCols: Set<string> | null;
  selectedColumn: string | null; dimmed: boolean; selected: boolean; isFocus: boolean; hiddenUp: number; hiddenDown: number;
  onExpand: (side: "up" | "down") => void; onSelectColumn: (c: string | null) => void; onOpen: () => void;
}) {
  const Icon = KIND_ICON[node.kind];
  const hue = TYPE_HUE[node.kind];
  const color = hueColor(hue);
  const { rows, total, filtered } = visibleColumns(node, state, focusCols);
  const pages = Math.max(1, Math.ceil(rows.length / PAGE_ROWS));
  const page = Math.min(state.page, pages - 1);
  const shown = rows.slice(page * PAGE_ROWS, page * PAGE_ROWS + PAGE_ROWS);
  const typeOf = new Map(node.columns.map((c) => [c.name, c.type]));
  const noPointer = (e: React.SyntheticEvent) => e.stopPropagation();
  const glow = selected ? "0 0 0 1px var(--accent), 0 0 0 4px var(--ring)" : isFocus ? `0 0 0 1px ${color}, 0 0 34px -10px ${color}` : "var(--shadow-card)";

  return (
    <div style={{ position: "absolute", left: x, top: y, width: NODE_W }} className={cx("transition-opacity", dimmed && "opacity-40")} data-node={node.id}>
      <div className="absolute -top-5 left-0 flex items-center gap-1.5 text-[11px] font-medium uppercase leading-4 tracking-wider" style={{ color }}>
        <span aria-hidden className="size-1.5 rounded-full" style={{ background: color, boxShadow: `0 0 8px ${color}` }} />
        {node.dbt ? `${KIND_LABEL[node.kind]} (${node.dbt.resource_type})` : KIND_LABEL[node.kind]}
        {isFocus && <Badge tone="info" className="ml-1 h-4 px-1.5 text-[10px] normal-case tracking-normal">Focus</Badge>}
      </div>
      <div className={cx("relative overflow-hidden rounded-lg border bg-[var(--panel)] transition-[border-color,box-shadow]", selected ? "border-[var(--accent)]" : "border-[var(--line-strong)] hover:border-[var(--muted)]")}
        style={{ boxShadow: glow }} onMouseDown={noPointer}>
        <span aria-hidden className="pointer-events-none absolute inset-x-0 top-0 h-0.5" style={{ background: `linear-gradient(90deg, ${color}, transparent 85%)` }} />
        <div className="relative flex flex-col gap-2 px-3 pt-3" style={{ height: HEADER_H }}>
          <div className="flex items-center gap-2">
            <IconTile icon={<Icon />} hue={hue} size="md" />
            <button type="button" onClick={onOpen} className="min-w-0 flex-1 cursor-pointer text-left" title={node.fqn ?? node.name}>
              <span className="block truncate text-[13px] font-semibold leading-4">{node.name}</span>
              <span className="block truncate text-[12px] leading-4 text-[var(--muted)]">{node.schema ?? node.fqn ?? ""}</span>
            </button>
            <IconButton label={`Details for ${node.name}`} size="sm" tooltip={false} icon={<MoreHorizontal />} onClick={onOpen} />
          </div>
          <div className="flex items-center gap-1.5 pl-1 text-[12px] leading-5 text-[var(--muted)]"><User size={14} className="shrink-0" /><span className="truncate">{node.owner ?? "Unknown owner"}</span></div>
        </div>
        {node.columns.length > 0 && (
          <div className="border-t border-[var(--divider)] px-2" style={{ paddingBottom: BODY_PAD, paddingTop: BODY_PAD }}>
            <input value={state.search} onChange={(e) => onState({ ...state, search: e.target.value, page: 0 })} placeholder="Search columns" aria-label={`Search columns in ${node.name}`}
              style={{ height: SEARCH_H }} className="w-full rounded border border-[var(--control-border)] bg-[var(--surface-2)] px-2 text-[12px] outline-none placeholder:text-[var(--faint)] focus:border-[var(--accent)] focus:shadow-[0_0_0_3px_var(--ring)]" />
            <div className="flex items-center justify-between text-[12px] text-[var(--muted)]" style={{ height: COUNT_H, marginTop: GAP, marginBottom: GAP }}>
              <span>{filtered ? `Showing ${rows.length} of ${total} columns` : `${rows.length}${rows.length !== total ? ` of ${total}` : ""} columns`}</span>
              {filtered && <button type="button" onClick={() => onState({ ...state, showAll: true, page: 0 })} className="h-5 cursor-pointer rounded border border-[var(--control-border)] px-2 text-[12px] text-[var(--text)] hover:bg-[var(--hover)]">Show all columns</button>}
              {!filtered && focusCols && state.showAll && <button type="button" onClick={() => onState({ ...state, showAll: false, page: 0 })} className="cursor-pointer text-[var(--link)] hover:underline">Only lineage columns</button>}
            </div>
            {shown.length === 0 && <div className="px-2 text-[12px] text-[var(--muted)]" style={{ height: ROW_H, lineHeight: `${ROW_H}px` }}>No matching columns</div>}
            {shown.map((c) => (
              <button key={c} type="button" onClick={() => onSelectColumn(selectedColumn === c ? null : c)} style={{ height: ROW_H }} aria-pressed={selectedColumn === c}
                className={cx("flex w-full cursor-pointer items-center gap-3 rounded-sm border-b border-[var(--divider)] px-2 text-left text-[13px] last:border-b-0", selectedColumn === c ? "bg-[var(--selected)] shadow-[inset_2px_0_0_var(--accent)]" : "hover:bg-[var(--hover)]")}>
                <span className="flex w-4 shrink-0 justify-center"><ColumnTypeIcon type={typeOf.get(c) ?? ""} /></span>
                <span className="min-w-0 flex-1 truncate">{c}</span>
              </button>
            ))}
            {rows.length > PAGE_ROWS && (
              <div className="flex items-center justify-center gap-6 text-[12px]" style={{ height: PAGER_H }}>
                <button type="button" disabled={page === 0} onClick={() => onState({ ...state, page: page - 1 })} className="flex cursor-pointer items-center gap-1 text-[var(--link)] disabled:cursor-default disabled:text-[var(--faint)]"><ChevronLeft size={14} />Previous</button>
                <span className="text-[var(--muted)]">{page + 1} / {pages}</span>
                <button type="button" disabled={page >= pages - 1} onClick={() => onState({ ...state, page: page + 1 })} className="flex cursor-pointer items-center gap-1 text-[var(--link)] disabled:cursor-default disabled:text-[var(--faint)]">Next<ChevronRight size={14} /></button>
              </div>
            )}
          </div>
        )}
      </div>
      {hiddenUp > 0 && <ExpandHandle side="left" count={hiddenUp} color={color} onClick={() => onExpand("up")} />}
      {hiddenDown > 0 && <ExpandHandle side="right" count={hiddenDown} color={color} onClick={() => onExpand("down")} />}
    </div>
  );
}

function ExpandHandle({ side, count, color, onClick }: { side: "left" | "right"; count: number; color: string; onClick: () => void }) {
  return (
    <button type="button" onMouseDown={(e) => e.stopPropagation()} onClick={onClick} aria-label={`Show ${count} ${side === "left" ? "upstream" : "downstream"} assets`} title={`Show ${count} ${side === "left" ? "upstream" : "downstream"}`}
      style={{ top: HANDLE_Y - 10, [side]: -10, borderColor: color }} className="absolute grid size-5 cursor-pointer place-items-center rounded-full border bg-[var(--surface-3)] text-[var(--text)] transition-transform hover:scale-110 hover:bg-[var(--surface-4)]">
      <Plus size={12} />
    </button>
  );
}
