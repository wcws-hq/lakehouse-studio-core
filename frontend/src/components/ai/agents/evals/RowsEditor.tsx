// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Plus, Trash2 } from "lucide-react";
import { Button, IconButton, TextArea } from "@/components/shell";
import type { EvalRow } from "./types";

export type EditRow = { key: string; id?: string; input: string; expected: string; rubric: string };
export type RowPayload = { id?: string; input: string; expected: string | null; rubric: string | null };

let seq = 0;
export const blankRow = (): EditRow => ({ key: `new-${++seq}`, input: "", expected: "", rubric: "" });
export const fromRows = (rows: EvalRow[]): EditRow[] => rows.map((r) => ({ key: r.id, id: r.id, input: r.input, expected: r.expected ?? "", rubric: r.rubric ?? "" }));

/** Rows the server should store: fully empty rows are dropped, blank optional fields become null. */
export function toPayload(rows: EditRow[]): RowPayload[] {
  return rows
    .filter((r) => r.input.trim() || r.expected.trim() || r.rubric.trim())
    .map((r) => ({ ...(r.id ? { id: r.id } : {}), input: r.input, expected: r.expected.trim() || null, rubric: r.rubric.trim() || null }));
}

/** First problem that stops a save, or null. */
export function rowsError(rows: EditRow[]): string | null {
  const kept = toPayload(rows);
  if (kept.length === 0) return "Add at least one row with an input.";
  const bad = kept.findIndex((r) => !r.input.trim());
  return bad >= 0 ? `Row ${bad + 1} has no input.` : null;
}

const CELL = "min-h-[56px] text-[13px]";
const HEAD = "h-9 whitespace-nowrap border-b border-[var(--line)] px-2 text-left text-[12px] font-semibold tracking-wide text-[var(--muted)]";

export default function RowsEditor({ rows, onChange }: { rows: EditRow[]; onChange: (rows: EditRow[]) => void }) {
  const set = (key: string, patch: Partial<EditRow>) => onChange(rows.map((r) => (r.key === key ? { ...r, ...patch } : r)));
  return (
    <div>
      <div className="overflow-x-auto">
        <table className="w-full table-fixed border-collapse text-[13px]">
          <colgroup><col style={{ width: 36 }} /><col style={{ width: "38%" }} /><col style={{ width: "30%" }} /><col /><col style={{ width: 40 }} /></colgroup>
          <thead>
            <tr>
              {["#", "Input", "Expected answer", "Rubric", ""].map((h, i) => (
                <th key={i} scope="col" className={HEAD}>{h || <span className="sr-only">Remove</span>}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={r.key} className="border-b border-[var(--divider)] align-top">
                <td className="px-2 py-3 text-[var(--muted)]">{i + 1}</td>
                <td className="p-1"><TextArea className={CELL} value={r.input} onChange={(e) => set(r.key, { input: e.target.value })} placeholder="The question or prompt" aria-label={`Row ${i + 1} input`} /></td>
                <td className="p-1"><TextArea className={CELL} value={r.expected} onChange={(e) => set(r.key, { expected: e.target.value })} placeholder="Reference answer (optional)" aria-label={`Row ${i + 1} expected answer`} /></td>
                <td className="p-1"><TextArea className={CELL} value={r.rubric} onChange={(e) => set(r.key, { rubric: e.target.value })} placeholder="How to grade this row (optional)" aria-label={`Row ${i + 1} rubric`} /></td>
                <td className="px-1 py-2"><IconButton label={`Remove row ${i + 1}`} size="sm" icon={<Trash2 />} disabled={rows.length === 1} onClick={() => onChange(rows.filter((x) => x.key !== r.key))} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <Button className="mt-3" icon={<Plus />} onClick={() => onChange([...rows, blankRow()])}>Add row</Button>
    </div>
  );
}
