// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { CalendarDays, CalendarRange, Filter, ListFilter, Minus, SlidersHorizontal, TextCursorInput } from "lucide-react";
import { IconButton, Menu, Select, type MenuEntry } from "@/components/shell";
import type { DataStates, Dataset, FilterBinding, FilterConfig, FilterKind, Widget } from "../types";
import FieldPicker from "./FieldPicker";
import { PANEL_INPUT, Section, CheckRow } from "./ui";

const KINDS: { value: FilterKind; label: string; icon: React.ReactNode }[] = [
  { value: "multiple", label: "Multiple values", icon: <ListFilter size={16} /> },
  { value: "single", label: "Single value", icon: <Filter size={16} /> },
  { value: "date", label: "Date picker", icon: <CalendarDays size={16} /> },
  { value: "date_range", label: "Date range picker", icon: <CalendarRange size={16} /> },
  { value: "text", label: "Text entry", icon: <TextCursorInput size={16} /> },
  { value: "range", label: "Range slider", icon: <SlidersHorizontal size={16} /> },
];

const bindingKey = (b: FilterBinding) => `${b.kind}:${b.dataset_id}:${b.kind === "field" ? b.field : b.param}`;

function DefaultEditor({ f, onChange }: { f: FilterConfig; onChange: (d: string) => void }) {
  if (f.kind === "multiple") {
    let list: string[] = [];
    try { list = f.default ? (JSON.parse(f.default) as string[]) : []; } catch { list = []; }
    return <input value={list.join(", ")} placeholder="All" onChange={(e) => { const v = e.target.value.split(",").map((s) => s.trim()).filter(Boolean); onChange(v.length ? JSON.stringify(v) : ""); }} className={PANEL_INPUT} aria-label="Default values" />;
  }
  if (f.kind === "date_range" || f.kind === "range") {
    let pair: string[] = ["", ""];
    try { if (f.default) pair = JSON.parse(f.default) as string[]; } catch { pair = ["", ""]; }
    const type = f.kind === "range" ? "number" : "date";
    return (
      <div className="flex gap-2">
        <input type={type} value={pair[0] ?? ""} onChange={(e) => onChange(JSON.stringify([e.target.value, pair[1] ?? ""]))} className={PANEL_INPUT} aria-label="Default from" />
        <input type={type} value={pair[1] ?? ""} onChange={(e) => onChange(JSON.stringify([pair[0] ?? "", e.target.value]))} className={PANEL_INPUT} aria-label="Default to" />
      </div>
    );
  }
  return <input type={f.kind === "date" ? "date" : "text"} value={f.default} placeholder={f.kind === "single" ? "All" : ""} onChange={(e) => onChange(e.target.value)} className={PANEL_INPUT} aria-label="Default value" />;
}

/** Filter widget configuration: control type, bound fields and parameters, cascading and defaults. */
export default function FilterPanel({ widget, datasets, states, onChange }: {
  widget: Widget;
  datasets: Dataset[];
  states: DataStates;
  onChange: (patch: Partial<Widget>) => void;
}) {
  const f = widget.filter!;
  const set = (p: Partial<FilterConfig>) => onChange({ filter: { ...f, ...p } });
  const dsName = (id: string) => datasets.find((d) => d.id === id)?.name ?? "Missing dataset";
  const bound = (b: FilterBinding) => f.bindings.some((x) => bindingKey(x) === bindingKey(b));
  const fields = f.bindings.filter((b): b is Extract<FilterBinding, { kind: "field" }> => b.kind === "field");
  const params = f.bindings.filter((b): b is Extract<FilterBinding, { kind: "param" }> => b.kind === "param");
  const paramItems: MenuEntry[] = datasets.flatMap((d) => d.params.map((p) => ({
    label: `:${p.name}`, description: d.name,
    disabled: bound({ kind: "param", dataset_id: d.id, param: p.name }),
    onSelect: () => set({ bindings: [...f.bindings, { kind: "param", dataset_id: d.id, param: p.name }] }),
  } as MenuEntry)));
  const current = KINDS.find((k) => k.value === f.kind)!;
  const rows = (list: FilterBinding[], label: (b: FilterBinding) => string) => list.map((b) => (
    <div key={bindingKey(b)} className="mb-1 flex h-9 items-center gap-2 rounded-md border border-[var(--line)] bg-[var(--surface-2)] pl-2 pr-1">
      <div className="min-w-0 flex-1"><div className="truncate font-semibold leading-4">{label(b)}</div><div className="truncate text-[11px] leading-3 text-[var(--muted)]">{dsName(b.dataset_id)}</div></div>
      <IconButton label="Remove binding" icon={<Minus />} size="sm" tooltip={false} onClick={() => set({ bindings: f.bindings.filter((x) => x !== b) })} />
    </div>
  ));

  return (
    <>
      <Section title="Filter">
        <Select value={f.kind} onChange={(kind) => set({ kind, default: "" })} className="w-full" aria-label="Filter type" prefix={current.icon}
          options={KINDS.map((k) => ({ value: k.value, label: <span className="flex items-center gap-2">{k.icon}{k.label}</span> }))} />
      </Section>
      <Section title="Fields" action={<FieldPicker datasets={datasets} states={states} label="Add field" onPick={(c) => { const b: FilterBinding = { kind: "field", dataset_id: c.datasetId, field: c.field }; if (!bound(b)) set({ bindings: [...f.bindings, b] }); }} />}>
        {fields.length > 0 && rows(fields, (b) => (b.kind === "field" ? b.field : b.param))}
      </Section>
      <Section title="Parameters" action={<Menu align="end" disabled={paramItems.length === 0} items={paramItems} trigger={
        <IconButton label={paramItems.length === 0 ? "Add a parameter to a dataset first" : "Add parameter"} icon={<span className="text-[16px] leading-4">+</span>} size="sm" disabled={paramItems.length === 0} />} />}>
        {params.length > 0 && rows(params, (b) => `:${b.kind === "field" ? b.field : b.param}`)}
      </Section>
      <Section title="Settings">
        <div className="flex flex-col gap-2">
          {f.kind === "single" && <CheckRow checked={f.allow_all} onChange={(v) => set({ allow_all: v })}>Allow <em>All</em></CheckRow>}
          {(f.kind === "single" || f.kind === "multiple") && <CheckRow checked={f.cascade} onChange={(v) => set({ cascade: v })}>Limit values by other filters</CheckRow>}
          <label className="flex flex-col gap-1 text-[12px] text-[var(--muted)]">Default value
            <DefaultEditor f={f} onChange={(d) => set({ default: d })} />
          </label>
        </div>
      </Section>
    </>
  );
}
