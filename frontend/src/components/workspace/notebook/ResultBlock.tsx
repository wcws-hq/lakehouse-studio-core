// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useContext, useMemo, useRef, useState } from "react";
import { ChevronDown, Info, Maximize2, Plus } from "lucide-react";
import { FullscreenView } from "@/components/charts";
import { DataGrid, rowCountLabel, type GridCounts, type GridHandle } from "@/components/grid";
import { ExportMenu } from "@/components/export";
import { IconButton, Menu, cx } from "@/components/shell";
import type { Table, Viz } from "../types";
import { CellFullscreenContext } from "./fullscreen";
import { formatRuntime } from "./lang";
import VizChart from "./VizChart";
import VizEditor from "./VizEditor";

/** One table output of a cell: Table and chart tabs, download, and the stats footer. The table is a DataGrid with its own search, filters and column list. */
export default function ResultBlock({ table, tableIndex, views, durationMs, ranAt, fileName, note, onViews }: {
  table: Table; tableIndex: number; views: Viz[]; durationMs: number; ranAt: number; fileName: string; note?: boolean; onViews: (views: Viz[]) => void;
}) {
  const [active, setActive] = useState<string>("table");
  const [editing, setEditing] = useState<{ viz: Viz | null } | null>(null);
  const [expanded, setExpanded] = useState(false);
  const [counts, setCounts] = useState<GridCounts | null>(null);
  const inline = useRef<GridHandle>(null);
  const full = useRef<GridHandle>(null);
  const cellFullscreen = useContext(CellFullscreenContext);
  const columns = useMemo(() => table.columns.map((name, i) => ({ name, type: table.types?.[i] })), [table.columns, table.types]);
  const [renaming, setRenaming] = useState<string | null>(null);
  const current = views.find((v) => v.id === active) ?? null;
  const showing = current ? "chart" : "table";

  const tabClass = (on: boolean) => cx("relative flex h-10 items-center gap-1 px-3.5 text-[13px] font-medium after:absolute after:inset-x-2 after:bottom-0 after:h-0.5 after:rounded-full",
    on ? "text-[var(--text)] after:bg-[image:var(--grad-primary)] after:shadow-[0_0_10px_var(--accent)]" : "text-[var(--muted)] hover:text-[var(--text)]");
  const grid = (fill: boolean) => (
    <DataGrid ref={fill ? full : inline} columns={columns} rows={table.rows} download={fill ? { fileName } : false}
      maxHeight={fill ? undefined : cellFullscreen ? "calc(100vh - 260px)" : 340} footer={false} onViewChange={setCounts} />
  );
  /** What the table shows right now (filters, sort, hidden columns); the raw output while a chart tab is open. */
  const shown = () => (expanded ? full.current : inline.current)?.view() ?? { columns, rows: table.rows };

  const saveViz = (viz: Viz) => {
    onViews(views.some((v) => v.id === viz.id) ? views.map((v) => (v.id === viz.id ? viz : v)) : [...views, viz]);
    setActive(viz.id);
    setEditing(null);
  };

  return (
    <div className="border-t border-[var(--divider)] first:border-t-0">
      <div className="flex items-center border-b border-[var(--divider)] pl-1 pr-3">
        <div className="flex items-center" role="tablist">
          <button type="button" role="tab" aria-selected={showing === "table"} onClick={() => setActive("table")} className={tabClass(showing === "table")}>Table</button>
          {views.map((v) => (
            <div key={v.id} className={tabClass(active === v.id)}>
              {renaming === v.id ? (
                <input autoFocus defaultValue={v.name} aria-label="Visualization name" className="h-6 w-28 rounded border border-[var(--accent)] bg-[var(--surface-2)] px-1 text-[13px] outline-none shadow-[0_0_0_3px_var(--ring)]"
                  onBlur={(e) => { onViews(views.map((x) => (x.id === v.id ? { ...x, name: e.target.value.trim() || x.name } : x))); setRenaming(null); }}
                  onKeyDown={(e) => { if (e.key === "Enter" || e.key === "Escape") e.currentTarget.blur(); }} />
              ) : (
                <button type="button" role="tab" aria-selected={active === v.id} onClick={() => setActive(v.id)}>{v.name}</button>
              )}
              <Menu trigger={<IconButton label={`${v.name} options`} icon={<ChevronDown />} size="sm" tooltip={false} className="size-5!" />} items={[
                { label: "Edit visualization", onSelect: () => setEditing({ viz: v }) },
                { label: "Rename", onSelect: () => setRenaming(v.id) },
                { label: "Duplicate", onSelect: () => onViews([...views, { ...v, id: crypto.randomUUID().slice(0, 8), name: `${v.name} copy` }]) },
                { type: "separator" },
                { label: "Delete", danger: true, onSelect: () => { onViews(views.filter((x) => x.id !== v.id)); setActive("table"); } },
              ]} />
            </div>
          ))}
          <Menu trigger={<IconButton label="Add visualization" icon={<Plus />} size="sm" className="ml-1" />} items={[{ label: "Visualization", onSelect: () => setEditing({ viz: null }) }]} />
        </div>
        <div className="ml-auto flex items-center gap-1">
          {showing === "table" && <IconButton label="Full screen" icon={<Maximize2 />} size="sm" onClick={() => setExpanded(true)} />}
        </div>
      </div>
      <div className="px-0">{current ? <VizChart viz={current} table={table} height={340} /> : grid(false)}</div>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-[var(--divider)] px-3 py-2 text-[12px] text-[var(--muted)]">
        <ExportMenu frame={shown} fileName={fileName} align="start" />
        <span className="tnum">{rowCountLabel(!current && counts ? counts : { shown: table.rows.length, total: table.rows.length })}</span>
        {ranAt > 0 && <span className="tnum">{formatRuntime(durationMs)} runtime</span>}
        {ranAt > 0 && <span className="ml-auto tnum">Refreshed at {new Date(ranAt).toLocaleString(undefined, { dateStyle: "short", timeStyle: "short" })}</span>}
        {ranAt === 0 && <span className="ml-auto">Running</span>}
      </div>
      {table.truncated && <div className="mx-3 mb-3 flex items-center gap-2 rounded-md border border-[var(--accent-5-line)] bg-[var(--warn-bg)] px-3 py-1.5 text-[12px] text-[var(--warn)]"><Info size={14} className="shrink-0" />Result truncated to the first {table.rows.length.toLocaleString()} rows.</div>}
      {note && (
        <div className="mx-3 mb-3 flex items-center gap-2 rounded-md border border-[var(--accent-line)] bg-[var(--info-bg)] px-3 py-2">
          <Info size={16} className="shrink-0 text-[var(--accent-text)]" />
          <span>This result is stored as <code className="mono rounded bg-[var(--surface-4)] px-1.5 py-0.5 text-[12px]">_sqldf</code> and can be used in Python cells.</span>
        </div>
      )}
      {editing && <VizEditor table={table} tableIndex={tableIndex} initial={editing.viz} onSave={saveViz} onClose={() => setEditing(null)} />}
      {expanded && !current && <FullscreenView title="Table" onClose={() => setExpanded(false)}>{grid(true)}</FullscreenView>}
    </div>
  );
}
