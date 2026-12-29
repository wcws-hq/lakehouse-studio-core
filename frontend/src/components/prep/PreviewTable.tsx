// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Hash, Calendar, ToggleLeft, Type } from "lucide-react";
import { NUMERIC_TYPE } from "./types";

function cell(v: unknown): { text: string; kind: "null" | "num" | "text" } {
  if (v === null || v === undefined) return { text: "null", kind: "null" };
  if (typeof v === "number") return { text: Number.isInteger(v) ? String(v) : String(Number(v.toPrecision(12))), kind: "num" };
  if (typeof v === "object") return { text: JSON.stringify(v), kind: "text" };
  return { text: String(v), kind: "text" };
}

function TypeIcon({ type }: { type: string }) {
  const t = type.toUpperCase();
  if (NUMERIC_TYPE.test(t)) return <Hash size={12} aria-label="number" />;
  if (/^(DATE|TIME)/.test(t)) return <Calendar size={12} aria-label="date or time" />;
  if (t.startsWith("BOOL")) return <ToggleLeft size={12} aria-label="boolean" />;
  return <Type size={12} aria-label="text" />;
}

/** Dense data grid for a node preview: sticky header with a type icon per column, a row number column, right aligned numbers. */
export default function PreviewTable({ columns, rows }: { columns: { name: string; type: string }[]; rows: unknown[][] }) {
  return (
    <table className="w-full border-collapse text-[13px]">
      <thead className="sticky top-0 z-10 bg-[var(--panel)]">
        <tr>
          <th className="w-12 border-b border-[var(--divider)] px-2 py-1.5 text-right font-normal text-[var(--muted)]">#</th>
          {columns.map((c, i) => (
            <th key={i} className="whitespace-nowrap border-b border-l border-[var(--divider)] px-3 py-1.5 text-left font-semibold">
              <span className="inline-flex items-center gap-1.5"><span className="text-[var(--muted)]"><TypeIcon type={c.type} /></span>{c.name}</span>
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map((r, ri) => (
          <tr key={ri} className="hover:bg-[var(--hover)]">
            <td className="border-b border-[var(--divider)] px-2 py-1 text-right text-[var(--muted)]">{ri + 1}</td>
            {r.map((v, ci) => {
              const c = cell(v);
              return (
                <td key={ci} title={c.text} className={`max-w-[360px] truncate border-b border-l border-[var(--divider)] px-3 py-1 ${c.kind === "num" ? "text-right tabular-nums" : ""} ${c.kind === "null" ? "italic text-[var(--muted)]" : ""}`}>{c.text}</td>
              );
            })}
          </tr>
        ))}
        {rows.length === 0 && <tr><td colSpan={columns.length + 1} className="px-3 py-4 text-center text-[var(--muted)]">This step produced no rows</td></tr>}
      </tbody>
    </table>
  );
}
