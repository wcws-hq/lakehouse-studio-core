// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Plus, Trash2 } from "lucide-react";
import { Button, IconButton, Input, Select, TextArea } from "@/components/shell";
import { Check } from "@/components/admin/ui";
import type { ContractColumn, Expectation } from "./types";

const TYPES: { value: string; label: string; column: boolean }[] = [
  { value: "not_null", label: "Not null", column: true },
  { value: "unique", label: "Unique", column: true },
  { value: "between", label: "Value between", column: true },
  { value: "in_set", label: "Value in set", column: true },
  { value: "regex", label: "Matches pattern", column: true },
  { value: "length_between", label: "Text length between", column: true },
  { value: "mean_between", label: "Mean between", column: true },
  { value: "row_count_between", label: "Row count between", column: false },
  { value: "freshness", label: "Newest value younger than", column: true },
  { value: "custom_sql", label: "Custom SQL (violating rows)", column: false },
];
const ROW_LEVEL = ["not_null", "unique", "between", "in_set", "regex", "length_between"];
const BOUNDS = ["between", "mean_between", "length_between", "row_count_between"];

/** A number box that keeps what the person typed ("-", "1.") and reports a number, or undefined when empty or not a number. */
function NumField({ value, onChange, label, placeholder }: { value: unknown; onChange: (n: number | undefined) => void; label: string; placeholder?: string }) {
  const [text, setText] = useState(typeof value === "number" ? String(value) : "");
  return (
    <Input aria-label={label} placeholder={placeholder ?? label} value={text} wrapperClassName="w-[110px]" inputMode="decimal"
      onChange={(e) => {
        setText(e.target.value);
        const n = Number(e.target.value);
        onChange(e.target.value.trim() !== "" && Number.isFinite(n) ? n : undefined);
      }} />
  );
}

function newId(): string {
  return `e${Math.random().toString(16).slice(2, 10)}`;
}

function blankExpectation(columns: ContractColumn[]): Expectation {
  return { id: newId(), type: "not_null", column: columns[0]?.name ?? null, params: {}, severity: "error", mostly: null, description: "" };
}

function ParamFields({ e, set }: { e: Expectation; set: (params: Record<string, unknown>) => void }) {
  const p = e.params;
  const put = (key: string, value: unknown) => {
    const next = { ...p };
    if (value === undefined || value === "" || value === false) delete next[key];
    else next[key] = value;
    set(next);
  };
  if (BOUNDS.includes(e.type)) {
    return (
      <div className="flex flex-wrap items-center gap-2">
        <NumField label="Minimum" value={p.min} onChange={(n) => put("min", n)} />
        <NumField label="Maximum" value={p.max} onChange={(n) => put("max", n)} />
        {e.type === "between" && (
          <>
            <Check checked={!!p.strict_min} onChange={(v) => put("strict_min", v)}>Min excluded</Check>
            <Check checked={!!p.strict_max} onChange={(v) => put("strict_max", v)}>Max excluded</Check>
          </>
        )}
      </div>
    );
  }
  if (e.type === "in_set") {
    const values = Array.isArray(p.values) ? (p.values as unknown[]).join(", ") : "";
    return <Input aria-label="Allowed values" placeholder="Allowed values, comma separated" defaultValue={values} wrapperClassName="w-full max-w-[520px]"
      onChange={(ev) => put("values", ev.target.value.split(",").map((v) => v.trim()).filter(Boolean))} />;
  }
  if (e.type === "regex") {
    return <Input aria-label="Pattern" placeholder="Regular expression" value={String(p.pattern ?? "")} className="mono" wrapperClassName="w-full max-w-[520px]" onChange={(ev) => put("pattern", ev.target.value)} />;
  }
  if (e.type === "freshness") {
    return <span className="flex items-center gap-2"><NumField label="Hours" value={p.max_age_hours} onChange={(n) => put("max_age_hours", n)} placeholder="Max age (hours)" /><span className="text-[12px] text-[var(--muted)]">hours</span></span>;
  }
  if (e.type === "custom_sql") {
    return <TextArea aria-label="Custom SQL" placeholder="select * from catalog.schema.table where <violation>" value={String(p.sql ?? "")} className="mono w-full max-w-[720px]" onChange={(ev) => put("sql", ev.target.value)} />;
  }
  return null;
}

/** Edits the expectation list of a contract in the shared definition shape (type, column, params, severity, mostly, description). */
export default function ExpectationsEditor({ value, onChange, columns }: { value: Expectation[]; onChange: (next: Expectation[]) => void; columns: ContractColumn[] }) {
  const patch = (i: number, change: Partial<Expectation>) => onChange(value.map((e, j) => (j === i ? { ...e, ...change } : e)));
  const columnOptions = columns.filter((c) => c.name).map((c) => ({ value: c.name, label: c.name }));
  return (
    <div className="flex flex-col gap-3">
      {value.length === 0 && <div className="text-[var(--muted)]">No expectations yet. Add checks that the data in this table must satisfy.</div>}
      {value.map((e, i) => {
        const def = TYPES.find((t) => t.value === e.type);
        return (
          <div key={e.id} className="rounded-lg border border-[var(--divider)] bg-[var(--surface-2)] p-3">
            <div className="flex flex-wrap items-center gap-2">
              <Select aria-label="Check type" value={e.type} className="w-[240px]" options={TYPES.map((t) => ({ value: t.value, label: t.label }))}
                onChange={(type) => patch(i, { type, params: {}, mostly: ROW_LEVEL.includes(type) ? e.mostly : null, column: TYPES.find((t) => t.value === type)?.column ? (e.column ?? columns[0]?.name ?? null) : null })} />
              {def?.column && <Select aria-label="Column" value={e.column ?? ""} className="w-[200px]" placeholder="Column" options={columnOptions} onChange={(column) => patch(i, { column })} />}
              <Select aria-label="Severity" value={e.severity} className="w-[120px]" options={[{ value: "error", label: "Error" }, { value: "warn", label: "Warning" }]}
                onChange={(severity) => patch(i, { severity: severity as Expectation["severity"] })} />
              {ROW_LEVEL.includes(e.type) && (
                <span className="flex items-center gap-1.5">
                  <NumField label="Required pass rate in percent" placeholder="Pass rate %" value={e.mostly === null ? undefined : Math.round(e.mostly * 10000) / 100}
                    onChange={(n) => patch(i, { mostly: n === undefined ? null : Math.min(1, Math.max(0, n / 100)) })} />
                  <span className="text-[12px] text-[var(--muted)]">% of rows must pass (empty: all)</span>
                </span>
              )}
              <IconButton label="Remove expectation" icon={<Trash2 />} className="ml-auto" onClick={() => onChange(value.filter((_, j) => j !== i))} />
            </div>
            <div className="mt-2"><ParamFields e={e} set={(params) => patch(i, { params })} /></div>
            <Input aria-label="Description" placeholder="Why this check exists (optional)" value={e.description} wrapperClassName="mt-2 w-full max-w-[720px]" onChange={(ev) => patch(i, { description: ev.target.value })} />
          </div>
        );
      })}
      <div><Button icon={<Plus />} onClick={() => onChange([...value, blankExpectation(columns)])}>Add expectation</Button></div>
    </div>
  );
}
