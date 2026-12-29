// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Button, Field, Input, Select, TextArea } from "@/components/shell";
import { NO_COLUMN, ROW_LEVEL, TYPE_HINT, TYPE_LABEL, type ExpType, type Expectation, type Severity } from "./model";

export type ColumnInfo = { name: string; type: string };

type Draft = { id: string; type: ExpType; column: string; min: string; max: string; values: string; pattern: string; hours: string; sql: string; severity: Severity; mostly: string; description: string };

const RANGE: ExpType[] = ["between", "mean_between", "length_between", "row_count_between"];
const NUMERIC = /int|float|double|decimal|numeric|real|number|serial|money/i;
const TEXT = /char|text|string|uuid|enum|^name$/i;
const TIME = /timestamp|datetime|^date/i;

/** Columns a check type can be applied to, by the declared column type. */
function eligible(type: ExpType, columns: ColumnInfo[]): ColumnInfo[] {
  if (type === "between" || type === "mean_between") return columns.filter((c) => NUMERIC.test(c.type));
  if (type === "regex" || type === "length_between") return columns.filter((c) => TEXT.test(c.type));
  if (type === "freshness") return columns.filter((c) => TIME.test(c.type));
  return columns;
}

function toDraft(e: Expectation | null): Draft {
  const p = e?.params ?? {};
  return {
    id: e?.id ?? "", type: e?.type ?? "not_null", column: e?.column ?? "",
    min: p.min === undefined || p.min === null ? "" : String(p.min), max: p.max === undefined || p.max === null ? "" : String(p.max),
    values: Array.isArray(p.values) ? p.values.join("\n") : "", pattern: typeof p.pattern === "string" ? p.pattern : "",
    hours: p.max_age_hours === undefined ? "24" : String(p.max_age_hours), sql: typeof p.sql === "string" ? p.sql : "",
    severity: e?.severity ?? "error", mostly: e?.mostly ? String(Math.round(e.mostly * 100)) : "", description: e?.description ?? "",
  };
}

function toExpectation(d: Draft): Expectation | string {
  const params: Record<string, unknown> = {};
  if (RANGE.includes(d.type)) {
    for (const k of ["min", "max"] as const) {
      if (d[k].trim() === "") continue;
      const n = Number(d[k]);
      if (!Number.isFinite(n)) return `${k === "min" ? "Minimum" : "Maximum"} must be a number.`;
      params[k] = n;
    }
    if (params.min === undefined && params.max === undefined) return "Set a minimum, a maximum or both.";
  }
  if (d.type === "in_set") {
    const values = d.values.split("\n").map((v) => v.trim()).filter(Boolean);
    if (values.length === 0) return "Enter at least one allowed value, one per line.";
    params.values = values;
  }
  if (d.type === "regex") {
    if (!d.pattern) return "Enter a regular expression.";
    params.pattern = d.pattern;
  }
  if (d.type === "freshness") {
    const h = Number(d.hours);
    if (!(h > 0)) return "Enter the maximum age in hours.";
    params.max_age_hours = h;
  }
  if (d.type === "custom_sql") {
    if (!d.sql.trim()) return "Enter a SELECT statement that returns the violating rows.";
    params.sql = d.sql.trim();
  }
  const needsColumn = !NO_COLUMN.includes(d.type);
  if (needsColumn && !d.column) return "Choose a column.";
  let mostly: number | null = null;
  if (ROW_LEVEL.includes(d.type) && d.mostly.trim() !== "") {
    const m = Number(d.mostly);
    if (!(m > 0 && m <= 100)) return "The share of rows that must pass has to be between 0 and 100 percent.";
    mostly = m === 100 ? null : m / 100;
  }
  return { id: d.id, type: d.type, column: needsColumn ? d.column : null, params, severity: d.severity, mostly, description: d.description.trim() };
}

/** Builder for one expectation. `onSubmit` receives the definition (the server assigns an id when it is blank). */
export function ExpectationForm({ columns, initial, canSql, onSubmit, onCancel }:
  { columns: ColumnInfo[]; initial: Expectation | null; canSql: boolean; onSubmit: (e: Expectation) => void; onCancel: () => void }) {
  const [d, setD] = useState<Draft>(() => toDraft(initial));
  const [problem, setProblem] = useState<string | null>(null);
  const set = (patch: Partial<Draft>) => { setD((cur) => ({ ...cur, ...patch })); setProblem(null); };
  const cols = eligible(d.type, columns);
  const types = (Object.keys(TYPE_LABEL) as ExpType[]).filter((t) => canSql || t !== "custom_sql" || initial?.type === "custom_sql");

  function submit() {
    const out = toExpectation(d);
    if (typeof out === "string") { setProblem(out); return; }
    onSubmit(out);
  }

  return (
    <div className="flex flex-col gap-3 rounded-lg border border-[var(--divider)] bg-[var(--surface-1)] p-4">
      <div className="grid grid-cols-2 gap-3">
        <Field label="Check" hint={TYPE_HINT[d.type]}>
          <Select<ExpType> value={d.type} aria-label="Check type" className="w-full" onChange={(type) => set({ type, column: eligible(type, columns).some((c) => c.name === d.column) ? d.column : "" })}
            options={types.map((t) => ({ value: t, label: TYPE_LABEL[t] }))} />
        </Field>
        {!NO_COLUMN.includes(d.type) && (
          <Field label="Column" required hint={cols.length === 0 ? "This table has no column this check can use." : undefined}>
            <Select<string> value={d.column || null} aria-label="Column" className="w-full" placeholder="Choose a column" onChange={(column) => set({ column })}
              options={cols.map((c) => ({ value: c.name, label: `${c.name} (${c.type})` }))} />
          </Field>
        )}
      </div>
      {RANGE.includes(d.type) && (
        <div className="grid grid-cols-2 gap-3">
          <Field label="Minimum"><Input wrapperClassName="w-full" inputMode="decimal" value={d.min} onChange={(e) => set({ min: e.target.value })} /></Field>
          <Field label="Maximum"><Input wrapperClassName="w-full" inputMode="decimal" value={d.max} onChange={(e) => set({ max: e.target.value })} /></Field>
        </div>
      )}
      {d.type === "in_set" && (
        <Field label="Allowed values" hint="One value per line.">
          <TextArea className="mono min-h-[88px]" spellCheck={false} value={d.values} onChange={(e) => set({ values: e.target.value })} />
        </Field>
      )}
      {d.type === "regex" && (
        <Field label="Regular expression" hint="RE2 syntax (no lookahead or backreferences). A value passes when it contains a match, so anchor with ^ and $ for a full match.">
          <Input wrapperClassName="w-full" className="mono" spellCheck={false} value={d.pattern} onChange={(e) => set({ pattern: e.target.value })} />
        </Field>
      )}
      {d.type === "freshness" && (
        <Field label="Maximum age in hours" hint="Fails when the newest value in the column is older than this."><Input wrapperClassName="w-[160px]" inputMode="decimal" value={d.hours} onChange={(e) => set({ hours: e.target.value })} /></Field>
      )}
      {d.type === "custom_sql" && (
        <Field label="SELECT returning the violating rows" hint="One read-only statement. It runs with the permissions and data policies of whoever runs the suite.">
          <TextArea className="mono min-h-[110px]" spellCheck={false} value={d.sql} placeholder="select * from catalog.schema.table where amount < 0" onChange={(e) => set({ sql: e.target.value })} />
        </Field>
      )}
      <div className="grid grid-cols-2 gap-3">
        <Field label="Severity" hint="Warnings are reported but do not fail the suite.">
          <Select<Severity> value={d.severity} aria-label="Severity" className="w-full" onChange={(severity) => set({ severity })}
            options={[{ value: "error", label: "Error" }, { value: "warn", label: "Warning" }]} />
        </Field>
        {ROW_LEVEL.includes(d.type) && (
          <Field label="Required share of rows (%)" hint="Leave blank to require every row.">
            <Input wrapperClassName="w-full" inputMode="decimal" placeholder="100" value={d.mostly} onChange={(e) => set({ mostly: e.target.value })} />
          </Field>
        )}
      </div>
      <Field label="Note"><Input wrapperClassName="w-full" maxLength={300} placeholder="Why this check exists" value={d.description} onChange={(e) => set({ description: e.target.value })} /></Field>
      {problem && <div role="alert" className="text-[12px] text-[var(--err)]">{problem}</div>}
      <div className="flex justify-end gap-2">
        <Button onClick={onCancel}>Cancel</Button>
        <Button variant="primary" onClick={submit}>{initial ? "Update check" : "Add check"}</Button>
      </div>
    </div>
  );
}
