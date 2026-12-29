// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import type { ReactNode } from "react";
import { ChartPie, Table } from "lucide-react";
import { SpecTableView } from "./SpecTableView";
import type { SpecTable } from "./spec";

/**
 * Frame of the charts that need a text alternative (sunburst, word cloud, map): the chart or, on request, its data as a table, plus one
 * status line below. The line carries what the picture leaves out (rows that could not be placed, words that did not fit).
 */
export function ViewAsTable({ chart, table, caption, note, noteTitle, asTable, onToggle }: {
  chart: ReactNode;
  /** Built only when the table is shown. */
  table: () => SpecTable;
  caption: string;
  note: string | null;
  /** Full text of the note when the line is too short for it. */
  noteTitle?: string;
  asTable: boolean;
  onToggle: () => void;
}) {
  return (
    <div className="flex size-full min-h-0 min-w-0 flex-col">
      <div className="relative min-h-0 flex-1">{asTable ? <SpecTableView table={table()} caption={caption} /> : chart}</div>
      <div className="flex min-h-6 shrink-0 flex-wrap items-end gap-x-2 gap-y-0.5 pt-1 text-[11px] leading-4 text-[var(--muted)]">
        <span role="status" className="line-clamp-3 min-w-0 flex-[1_1_9rem]" title={noteTitle ?? note ?? undefined}>{note}</span>
        <button
          type="button"
          aria-pressed={asTable}
          onClick={onToggle}
          className="inline-flex h-6 shrink-0 cursor-pointer items-center gap-1 rounded-md px-1.5 text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--accent)]"
        >
          {asTable ? <ChartPie size={12} aria-hidden /> : <Table size={12} aria-hidden />}
          {asTable ? "View as chart" : "View as table"}
        </button>
      </div>
    </div>
  );
}
