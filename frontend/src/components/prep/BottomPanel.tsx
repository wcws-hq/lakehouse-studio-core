// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef } from "react";
import { ChevronDown, ChevronUp, Copy, SquareTerminal, X } from "lucide-react";
import { Button } from "@/components/shell/Button";
import { IconButton } from "@/components/shell/IconButton";
import { Spinner } from "@/components/shell/Spinner";
import { cx } from "@/components/shell/cx";
import { copyText } from "@/components/shell";
import { ErrorBox } from "@/components/catalog/ui";
import PreviewTable from "./PreviewTable";
import { ExportMenu, readsRows } from "@/components/export";
import type { Col } from "./types";

export type PreviewTab = "data" | "sql" | "columns";
export type PanelState = "open" | "collapsed" | "closed";
export type PreviewData = { sql: string; columns: Col[]; rows: unknown[][]; truncated: boolean; duration_ms: number };
const TABS: { id: PreviewTab; label: string }[] = [{ id: "data", label: "Data" }, { id: "sql", label: "SQL" }, { id: "columns", label: "Columns" }];
export const PANEL_MIN = 140;
const HEADER = 32;

function Pending({ text }: { text: string }) {
  return <div className="flex items-center gap-2 p-4 text-[var(--muted)]"><Spinner />{text}</div>;
}

export default function BottomPanel({ state, height, onHeight, onState, tab, onTab, target, limit, columns, error, preview, previewError, sql, sqlError, engine, onOpenSql }: {
  state: PanelState; height: number; onHeight: (h: number) => void; onState: (s: PanelState) => void; tab: PreviewTab; onTab: (t: PreviewTab) => void;
  target: string | null; limit: number; columns: Col[]; error: string | null; preview: PreviewData | null; previewError: string | null;
  sql: string | null; sqlError: string | null; engine: string; onOpenSql: (sql: string) => void;
}) {
  const drag = useRef<{ y: number; h: number } | null>(null);
  if (state === "closed") return null;
  const open = state === "open";

  function onPointerDown(e: React.PointerEvent<HTMLDivElement>) {
    e.currentTarget.setPointerCapture(e.pointerId);
    drag.current = { y: e.clientY, h: height };
  }
  function onPointerMove(e: React.PointerEvent<HTMLDivElement>) {
    if (!drag.current) return;
    onHeight(Math.max(PANEL_MIN, Math.min(window.innerHeight * 0.7, drag.current.h + drag.current.y - e.clientY)));
  }

  return (
    <section aria-label="Preview" className="relative flex shrink-0 flex-col border-t border-[var(--divider)] bg-[var(--bg)]" style={{ height: open ? height : HEADER }}>
      {open && <div role="separator" aria-orientation="horizontal" aria-label="Resize the preview" onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={() => { drag.current = null; }}
        className="absolute inset-x-0 -top-1 z-20 h-2 cursor-row-resize touch-none hover:bg-[var(--selected)]" />}
      <div className="flex h-8 shrink-0 items-center gap-3 px-2">
        <span className="font-semibold">Preview</span>
        {target && <span className="truncate text-[var(--muted)]">{target}</span>}
        <div role="tablist" className="ml-2 flex items-center gap-1">
          {TABS.map((t) => (
            <button key={t.id} type="button" role="tab" aria-selected={open && tab === t.id} onClick={() => { onTab(t.id); onState("open"); }}
              className={cx("h-6 rounded px-2", open && tab === t.id ? "bg-[var(--selected)] text-[var(--accent-text)]" : "text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]")}>{t.label}</button>
          ))}
        </div>
        <div className="ml-auto flex items-center gap-1">
          <IconButton size="sm" label={open ? "Collapse preview" : "Expand preview"} icon={open ? <ChevronDown /> : <ChevronUp />} onClick={() => onState(open ? "collapsed" : "open")} />
          <IconButton size="sm" label="Close preview" icon={<X />} onClick={() => onState("closed")} />
        </div>
      </div>
      {open && (
        <div className="min-h-0 flex-1 overflow-auto border-t border-[var(--divider)]">
          {!target ? <div className="p-4 text-[var(--muted)]">Select a step to see its data, SQL and columns.</div>
            : error ? <div className="m-3"><ErrorBox key={error} message={error} /></div>
            : tab === "columns" ? (
              <table className="w-full max-w-2xl border-collapse text-[13px]">
                <thead className="sticky top-0 bg-[var(--panel)]"><tr><th className="border-b border-[var(--divider)] px-3 py-1.5 text-left font-semibold">Column</th><th className="border-b border-[var(--divider)] px-3 py-1.5 text-left font-semibold">Type</th></tr></thead>
                <tbody>{columns.map((c, i) => <tr key={`${i}:${c.name}`}><td className="mono border-b border-[var(--divider)] px-3 py-1">{c.name}</td><td className="border-b border-[var(--divider)] px-3 py-1 text-[var(--muted)]">{c.type || "unknown"}</td></tr>)}
                  {columns.length === 0 && <tr><td colSpan={2} className="px-3 py-4 text-[var(--muted)]">Columns appear once the step is configured.</td></tr>}</tbody>
              </table>
            ) : tab === "data" ? (
              previewError ? <div className="m-3"><ErrorBox key={previewError} message={previewError} /></div>
                : preview ? <><PreviewTable columns={preview.columns} rows={preview.rows} />
                  <div className="sticky bottom-0 flex items-center gap-2 border-t border-[var(--divider)] bg-[var(--bg)] px-3 py-1 text-[12px] text-[var(--muted)]">
                    <span className="min-w-0 flex-1">{preview.rows.length.toLocaleString()} row{preview.rows.length === 1 ? "" : "s"}{preview.truncated ? `, first ${limit.toLocaleString()} shown` : ""} · {preview.duration_ms} ms on {engine}</span>
                    <ExportMenu frame={() => ({ columns: preview.columns, rows: preview.rows })} fileName={`${target ?? "step"}-preview`} full={readsRows(preview.sql) ? { statement: preview.sql, engine } : null} />
                  </div></>
                : <Pending text="Running the preview" />
            ) : sqlError ? <div className="m-3"><ErrorBox key={sqlError} message={sqlError} /></div>
              : sql ? (
                <div className="p-3">
                  <div className="mb-2 flex gap-2">
                    <Button size="sm" icon={<SquareTerminal />} onClick={() => onOpenSql(sql)}>Open in SQL Editor</Button>
                    <Button size="sm" icon={<Copy />} onClick={() => void copyText(sql, "SQL")}>Copy SQL</Button>
                  </div>
                  <pre className="mono whitespace-pre-wrap text-[12px] leading-5">{sql}</pre>
                </div>
              ) : <Pending text="Generating SQL" />}
        </div>
      )}
    </section>
  );
}
