// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useRef } from "react";
import Link from "next/link";
import { ArrowDown, ArrowUp, CheckCircle2, Loader2, MinusCircle, XCircle } from "lucide-react";
import { Badge } from "@/components/shell";
import { fmtDuration, fmtNum, linkCls } from "@/components/ml/ui";
import { formatDate, timeAgo } from "@/components/workspace/ui";
import { useRunColor } from "./charts/colors";
import { sortKeyOf, type ColumnDef, type ColumnGroup, type SortState } from "./columns";
import { RunDot } from "./parts";
import { ResizeHandle, useColumnWidths } from "./resize";
import type { RunRow } from "./types";

const WIDTHS: Record<string, number> = { name: 260, "attr:created": 130, "attr:duration": 100, "attr:user": 140, "attr:source": 180, "attr:models": 180 };
const GROUP_ROW = 28;

function StatusIcon({ status }: { status: string }) {
  if (status === "FINISHED") return <CheckCircle2 size={16} className="shrink-0 text-[var(--ok)]" aria-label="Finished" />;
  if (status === "RUNNING") return <Loader2 size={16} className="shrink-0 animate-spin text-[var(--accent)]" aria-label="Running" />;
  if (status === "FAILED") return <XCircle size={16} className="shrink-0 text-[var(--err)]" aria-label="Failed" />;
  return <MinusCircle size={16} className="shrink-0 text-[var(--muted)]" aria-label={status.toLowerCase()} />;
}

const sourceName = (s: string | null) => (s ? s.split("/").pop() || s : "-");

function cell(c: string, r: RunRow) {
  const [kind, ...rest] = c.split(":");
  const key = rest.join(":");
  if (kind === "attr") {
    switch (key) {
      case "created": return <span title={formatDate(r.start_time)}>{timeAgo(r.start_time) || "-"}</span>;
      case "duration": return <span className="tnum">{fmtDuration(r.duration_ms)}</span>;
      case "user": return r.user ?? "-";
      case "source": return <span title={r.source ?? ""}>{sourceName(r.source)}</span>;
      case "models": return r.models.length === 0 ? "-" : <div className="flex gap-1 overflow-hidden">{r.models.map((m) => <Badge key={m.model_id} tone="violet" className="max-w-[160px] truncate">{m.name ?? m.model_id}</Badge>)}</div>;
    }
  }
  if (kind === "metric") return r.metrics[key] === undefined ? "-" : <span className="tnum">{fmtNum(r.metrics[key])}</span>;
  if (kind === "param") return r.params[key] ?? "-";
  return r.tags[key] ?? "-";
}

/** Sticky-header runs table with grouped columns, resizable widths, sortable headers and shift-click range selection. */
export function RunsTable({ runs, columns, defs, selected, onSelect, sort, onSort, experimentId, widthsKey, maxHeight }: {
  runs: RunRow[]; columns: string[]; defs: Map<string, ColumnDef>; selected: Set<string>; onSelect: (ids: Set<string>) => void;
  sort: SortState; onSort: (s: SortState) => void; experimentId: string; widthsKey: string; maxHeight: string;
}) {
  const runColor = useRunColor();
  const fallback = useCallback((id: string) => WIDTHS[id] ?? (id.startsWith("metric:") ? 130 : id.startsWith("param:") ? 130 : 150), []);
  const { width, startDrag } = useColumnWidths(widthsKey, fallback);
  const last = useRef<number | null>(null);
  const ids = ["name", ...columns];
  const total = 36 + ids.reduce((n, id) => n + width(id), 0);

  const groups: { group: ColumnGroup | null; span: number }[] = [{ group: null, span: 1 }];
  for (const c of columns) {
    const g = defs.get(c)?.group ?? "Attributes";
    const prev = groups[groups.length - 1];
    if (prev.group === g || (g === "Attributes" && prev.group === null)) prev.span++;
    else groups.push({ group: g, span: 1 });
  }
  groups[0].group = "Attributes";
  const hasGroups = groups.some((g) => g.group !== "Attributes");

  const allChecked = runs.length > 0 && runs.every((r) => selected.has(r.run_id));
  const pick = (index: number, on: boolean, shift: boolean) => {
    const next = new Set(selected);
    const [from, to] = shift && last.current !== null ? [Math.min(last.current, index), Math.max(last.current, index)] : [index, index];
    for (let i = from; i <= to; i++) { if (on) next.add(runs[i].run_id); else next.delete(runs[i].run_id); }
    last.current = index;
    onSelect(next);
  };
  const sortHeader = (id: string, label: string) => {
    const key = id === "name" ? "attributes.run_name" : sortKeyOf(id);
    if (!key) return <span className="truncate" title={label}>{label}</span>;
    const active = sort?.key === key ? sort.dir : null;
    const next: SortState = active === null ? { key, dir: "ASC" } : active === "ASC" ? { key, dir: "DESC" } : null;
    return (
      <button type="button" className="inline-flex max-w-full cursor-pointer items-center gap-1 hover:text-[var(--text)]" title={`Sort by ${label}`} onClick={() => onSort(next)}>
        <span className="truncate">{label}</span>
        {active === "ASC" && <ArrowUp size={12} className="shrink-0 text-[var(--accent-text)]" />}
        {active === "DESC" && <ArrowDown size={12} className="shrink-0 text-[var(--accent-text)]" />}
      </button>
    );
  };
  const headCls = "border-b border-[var(--line)] bg-[var(--bg)] px-3 text-left text-[12px] font-semibold tracking-wide text-[var(--muted)]";
  const check = "size-4 cursor-pointer accent-[var(--accent)]";
  const top = hasGroups ? GROUP_ROW : 0;

  return (
    <div className="overflow-auto rounded-lg border border-[var(--line)] bg-[var(--panel)] shadow-[var(--shadow-card)]" style={{ maxHeight }}>
      <table className="border-separate border-spacing-0 text-[13px]" style={{ tableLayout: "fixed", width: "100%", minWidth: total }}>
        <colgroup>
          <col style={{ width: 36 }} />
          {ids.map((id) => <col key={id} style={{ width: width(id) }} />)}
        </colgroup>
        <thead>
          {hasGroups && (
            <tr style={{ height: GROUP_ROW }}>
              <th className="sticky top-0 z-20 border-b border-[var(--divider)] bg-[var(--bg)]" />
              {groups.map((g, i) => (
                <th key={i} colSpan={g.span} className={`sticky top-0 z-20 border-b border-[var(--divider)] bg-[var(--bg)] px-3 text-left text-[11px] font-semibold uppercase tracking-wider text-[var(--faint)] ${g.group === "Attributes" ? "" : "border-l"}`}>
                  {g.group === "Attributes" ? "" : g.group}
                </th>
              ))}
            </tr>
          )}
          <tr className="h-[var(--row-h)]">
            <th className={`${headCls} sticky z-20 pl-3`} style={{ top }}>
              <input type="checkbox" className={check} aria-label="Select all runs" checked={allChecked} onChange={(e) => onSelect(e.target.checked ? new Set(runs.map((r) => r.run_id)) : new Set())} />
            </th>
            {ids.map((id) => {
              const label = id === "name" ? "Run name" : defs.get(id)?.label ?? id;
              return (
                <th key={id} className={`${headCls} sticky z-10`} style={{ top }}>
                  {sortHeader(id, label)}
                  <ResizeHandle label={label} onStart={(e) => startDrag(id, width(id), e)} />
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {runs.map((r, i) => {
            const on = selected.has(r.run_id);
            return (
              <tr key={r.run_id} className={`h-[var(--row-h)] hover:bg-[var(--hover)] ${on ? "bg-[var(--selected)] shadow-[inset_2px_0_0_var(--accent)]" : ""}`}>
                <td className="border-b border-[var(--divider)] pl-3">
                  <input type="checkbox" className={check} aria-label={`Select ${r.name}`} checked={on} onChange={() => undefined}
                    onClick={(e) => pick(i, e.currentTarget.checked, e.shiftKey)} />
                </td>
                <td className="border-b border-[var(--divider)] px-3 py-1">
                  <div className="flex min-w-0 items-center gap-2">
                    <StatusIcon status={r.status} />
                    <RunDot color={runColor(r.run_id)} />
                    <Link href={`/experiments/${experimentId}/runs/${r.run_id}`} className={`${linkCls} truncate font-medium`} title={r.name}>{r.name || r.run_id.slice(0, 8)}</Link>
                  </div>
                </td>
                {columns.map((c) => <td key={c} className="truncate border-b border-[var(--divider)] px-3 py-1">{cell(c, r)}</td>)}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
