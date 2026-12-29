// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type ReactNode } from "react";
import { ChevronDown, Minus } from "lucide-react";
import { IconButton, Select, cx } from "@/components/shell";
import { fieldRef } from "../charts/defaults";
import type { Agg, DataStates, DateBin, Dataset, FieldRef, Sort, ValueFormat } from "../types";
import FieldPicker, { type FieldChoice } from "./FieldPicker";
import { KindIcon, PANEL_INPUT, Section, type ColumnKind } from "./ui";

const AGGS: { value: Agg; label: string }[] = [
  { value: "none", label: "No aggregation" }, { value: "sum", label: "Sum" }, { value: "avg", label: "Average" }, { value: "count", label: "Count" },
  { value: "countdistinct", label: "Count distinct" }, { value: "min", label: "Min" }, { value: "max", label: "Max" }, { value: "median", label: "Median" },
];
const SORTS: { value: Sort; label: string }[] = [{ value: "none", label: "Data order" }, { value: "asc", label: "Ascending" }, { value: "desc", label: "Descending" }];
const BINS: { value: DateBin; label: string }[] = [
  { value: "none", label: "Exact value" }, { value: "year", label: "Year" }, { value: "quarter", label: "Quarter" }, { value: "month", label: "Month" },
  { value: "week", label: "Week" }, { value: "day", label: "Day" }, { value: "hour", label: "Hour" },
];
const FORMATS: { value: ValueFormat["type"]; label: string }[] = [
  { value: "auto", label: "Automatic" }, { value: "number", label: "Number" }, { value: "percent", label: "Percent" }, { value: "currency", label: "Currency" },
  { value: "date", label: "Date" }, { value: "datetime", label: "Date and time" }, { value: "text", label: "Text" },
];

function aggLabel(f: FieldRef): string {
  const a = AGGS.find((x) => x.value === f.agg);
  return f.agg === "none" ? f.field : `${a?.label}(${f.field})`;
}

function FieldRow({ f, kind, aggregate, sortable, onChange, onRemove }: {
  f: FieldRef; kind: ColumnKind | undefined; aggregate: boolean; sortable: boolean; onChange: (f: FieldRef) => void; onRemove: () => void;
}) {
  const [open, setOpen] = useState(false);
  return (
    <div className="mb-1 rounded-md border border-[var(--line)] bg-[var(--surface-2)]">
      <div className="flex h-8 items-center gap-2 pl-2 pr-1">
        <button type="button" onClick={() => setOpen((o) => !o)} aria-expanded={open} className="flex min-w-0 flex-1 cursor-pointer items-center gap-2 text-left">
          <KindIcon kind={kind} />
          <span className="min-w-0 flex-1 truncate font-semibold">{f.label || aggLabel(f)}</span>
          <ChevronDown size={14} className={cx("shrink-0 text-[var(--muted)] transition-transform", open && "rotate-180")} />
        </button>
        <IconButton label={`Remove ${f.field}`} icon={<Minus />} size="sm" tooltip={false} onClick={onRemove} />
      </div>
      {open && (
        <div className="flex flex-col gap-2 px-2 pb-2">
          <label className="flex flex-col gap-1 text-[12px] text-[var(--muted)]">Label
            <input value={f.label} placeholder={f.field} onChange={(e) => onChange({ ...f, label: e.target.value })} className={PANEL_INPUT} />
          </label>
          {aggregate && (
            <div className="flex flex-col gap-1 text-[12px] text-[var(--muted)]">Transform
              <Select value={f.agg} onChange={(v) => onChange({ ...f, agg: v })} options={AGGS} className="w-full" aria-label="Aggregation" />
            </div>
          )}
          {kind === "date" && (
            <div className="flex flex-col gap-1 text-[12px] text-[var(--muted)]">Date grouping
              <Select value={f.bin} onChange={(v) => onChange({ ...f, bin: v })} options={BINS} className="w-full" aria-label="Date grouping" />
            </div>
          )}
          {sortable && (
            <div className="flex flex-col gap-1 text-[12px] text-[var(--muted)]">Sort
              <Select value={f.sort} onChange={(v) => onChange({ ...f, sort: v })} options={SORTS} className="w-full" aria-label="Sort" />
            </div>
          )}
          <div className="flex flex-col gap-1 text-[12px] text-[var(--muted)]">Format
            <Select value={f.format.type} onChange={(v) => onChange({ ...f, format: { ...f.format, type: v } })} options={FORMATS} className="w-full" aria-label="Format" />
          </div>
        </div>
      )}
    </div>
  );
}

/** One encoding of a visualization: title, field picker and the chosen field(s) with their transform settings. */
export default function EncodingSlot({ title, fields, max, datasets, states, kinds, aggregate = true, sortable = true, onChange, onPick, children }: {
  title: string;
  fields: FieldRef[];
  max: number;
  datasets: Dataset[];
  states: DataStates;
  kinds: Record<string, ColumnKind>;
  aggregate?: boolean;
  sortable?: boolean;
  onChange: (fields: FieldRef[]) => void;
  onPick: (c: FieldChoice) => void;
  children?: ReactNode;
}) {
  return (
    <Section title={title} action={fields.length < max ? (
      <FieldPicker datasets={datasets} states={states} label={`Add ${title} field`} onPick={(c) => {
        onPick(c);
        const kind = kinds[c.field];
        const f = fieldRef(c.field, { agg: aggregate && kind === "number" && title !== "X axis" ? "sum" : "none" });
        onChange(max === 1 ? [f] : [...fields, f]);
      }} />
    ) : null}>
      {(fields.length > 0 || children) && (
        <div>
          {fields.map((f, i) => (
            <FieldRow key={`${f.field}-${i}`} f={f} kind={kinds[f.field]} aggregate={aggregate} sortable={sortable}
              onChange={(nf) => onChange(fields.map((x, j) => (j === i ? nf : x)))} onRemove={() => onChange(fields.filter((_, j) => j !== i))} />
          ))}
          {children}
        </div>
      )}
    </Section>
  );
}
