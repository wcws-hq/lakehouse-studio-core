// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import type { SpecTable } from "./spec";

const MAX_ROWS = 500;

function cell(v: string | number | null): string {
  if (v === null) return "";
  if (typeof v === "string") return v;
  return Number.isInteger(v) ? v.toLocaleString("en-US") : String(Number(v.toFixed(4)));
}

/** The data behind a chart as a table: the text alternative of charts that a screen reader cannot read from the picture. */
export function SpecTableView({ table, caption }: { table: SpecTable; caption: string }) {
  const shown = table.rows.slice(0, MAX_ROWS);
  return (
    <div className="absolute inset-0 overflow-auto rounded-[var(--radius,6px)] border border-[var(--divider)]" tabIndex={0} role="region" aria-label={`${caption}: data table`}>
      <table className="w-full border-collapse text-left text-[12px]">
        <caption className="sr-only">{caption}</caption>
        <thead className="sticky top-0 bg-[var(--panel)]">
          <tr>
            {table.columns.map((c) => (
              <th key={c} scope="col" className="border-b border-[var(--divider)] px-2 py-1 font-semibold text-[var(--muted)]">{c}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {shown.map((r, i) => (
            <tr key={i} className="border-b border-[var(--divider)] last:border-0">
              {r.map((v, j) => (
                <td key={j} className={`max-w-[260px] truncate px-2 py-1 ${typeof v === "number" ? "text-right tabular-nums" : ""}`} title={typeof v === "string" ? v : undefined}>{cell(v)}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {table.rows.length > MAX_ROWS && <div className="px-2 py-1.5 text-[11px] text-[var(--muted)]">Showing the first {MAX_ROWS.toLocaleString("en-US")} of {table.rows.length.toLocaleString("en-US")} rows. Download the CSV for all of them.</div>}
    </div>
  );
}
