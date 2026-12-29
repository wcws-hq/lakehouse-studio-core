// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { ArrowDown, ArrowUp, CalendarClock, Clock, FileText, ListChecks, MessageSquareText, Plus, Table2, Trash2, Users } from "lucide-react";
import { Button, Field, IconButton, Input, Select, TextArea } from "@/components/shell";
import { Check } from "@/components/admin/ui";
import { CellCheck, Card, Notice, send } from "../shared";
import ExpectationsEditor from "./ExpectationsEditor";
import { COMMON_TYPES, DEFAULT_SCHEDULE, type Contract, type ContractColumn, type Draft } from "./types";

const SCHEDULES = [
  { value: "0 6 * * *", label: "Daily at 06:00" },
  { value: "0 * * * *", label: "Every hour" },
  { value: "*/15 * * * *", label: "Every 15 minutes" },
  { value: "0 6 * * 1", label: "Mondays at 06:00" },
  { value: "", label: "Never (manual checks only)" },
];


function SchemaEditor({ value, onChange }: { value: ContractColumn[]; onChange: (next: ContractColumn[]) => void }) {
  const patch = (i: number, change: Partial<ContractColumn>) => onChange(value.map((c, j) => (j === i ? { ...c, ...change } : c)));
  const move = (i: number, by: number) => {
    const next = [...value];
    [next[i], next[i + by]] = [next[i + by], next[i]];
    onChange(next);
  };
  return (
    <div className="flex flex-col gap-2">
      <datalist id="contract-types">{COMMON_TYPES.map((t) => <option key={t} value={t} />)}</datalist>
      <div className="grid grid-cols-[minmax(120px,1.2fr)_minmax(120px,1fr)_72px_56px_minmax(120px,1.6fr)_88px] items-center gap-2 px-1 text-[12px] font-semibold text-[var(--muted)]">
        <span>Column</span><span>Type</span><span>Nullable</span><span>PII</span><span>Description</span><span />
      </div>
      {value.map((c, i) => (
        <div key={i} className="grid grid-cols-[minmax(120px,1.2fr)_minmax(120px,1fr)_72px_56px_minmax(120px,1.6fr)_88px] items-center gap-2">
          <Input aria-label="Column name" value={c.name} className="mono" onChange={(e) => patch(i, { name: e.target.value })} />
          <Input aria-label="Column type" list="contract-types" value={c.type} className="mono" onChange={(e) => patch(i, { type: e.target.value })} />
          <CellCheck label={`${c.name || "Column"} is nullable`} checked={c.nullable} onChange={(v) => patch(i, { nullable: v })} />
          <CellCheck label={`${c.name || "Column"} holds personal data`} checked={c.pii} onChange={(v) => patch(i, { pii: v })} />
          <Input aria-label="Column description" value={c.description} onChange={(e) => patch(i, { description: e.target.value })} />
          <span className="flex">
            <IconButton size="sm" label="Move up" icon={<ArrowUp />} disabled={i === 0} onClick={() => move(i, -1)} />
            <IconButton size="sm" label="Move down" icon={<ArrowDown />} disabled={i === value.length - 1} onClick={() => move(i, 1)} />
            <IconButton size="sm" label="Remove column" icon={<Trash2 />} onClick={() => onChange(value.filter((_, j) => j !== i))} />
          </span>
        </div>
      ))}
      <div><Button icon={<Plus />} onClick={() => onChange([...value, { name: "", type: "VARCHAR", nullable: true, description: "", pii: false }])}>Add column</Button></div>
    </div>
  );
}

/** Create or edit a contract. `existing` is set when editing (table and engine are fixed, the save becomes a new version when content changed). */
export default function ContractEditor({ initial, existing, onSaved, onCancel }: { initial: Draft; existing?: Contract; onSaved: (c: Contract) => void; onCancel: () => void }) {
  const [d, setD] = useState<Draft>(initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const errorBox = useRef<HTMLDivElement>(null);
  const set = (change: Partial<Draft>) => setD((prev) => ({ ...prev, ...change }));
  const names = d.schema.map((c) => c.name).filter(Boolean);
  const timeColumns = d.schema.filter((c) => c.name && /date|time/i.test(c.type));

  async function save() {
    setBusy(true);
    setError(null);
    try {
      const body = { ...d, schedule: d.schedule || null };
      const saved = existing
        ? await send<Contract>("PUT", `/api/contracts/${existing.id}`, body, true)
        : await send<Contract>("POST", "/api/contracts", body, true);
      onSaved(saved);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Saving failed");
      requestAnimationFrame(() => errorBox.current?.scrollIntoView({ block: "center", behavior: "smooth" }));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex max-w-[1100px] flex-col gap-4">
      <div className="flex flex-wrap items-center gap-3">
        <h2 className="min-w-0 flex-1 truncate text-[18px] font-semibold leading-7 tracking-[-0.01em]">{existing ? "Edit contract" : "New contract"} <span className="mono text-[var(--muted)]">{d.table}</span></h2>
        <Button onClick={onCancel} disabled={busy}>Cancel</Button>
        <Button variant="primary" loading={busy} onClick={() => void save()}>{existing ? "Save changes" : "Create contract"}</Button>
      </div>
      {error && <div ref={errorBox}><Notice tone="err">{error}</Notice></div>}
      <Card title="Basics" icon={<FileText />} hue="blue">
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          <Field label="Table"><Input aria-label="Table" value={d.table} disabled className="mono" wrapperClassName="w-full" /></Field>
          <Field label="Status" hint="Only active contracts are checked on schedule and by the CI check.">
            <Select aria-label="Status" className="w-full" value={d.status} options={[{ value: "draft", label: "Draft" }, { value: "active", label: "Active" }, { value: "deprecated", label: "Deprecated" }]}
              onChange={(status) => set({ status: status as Draft["status"] })} />
          </Field>
          <Field label="Owner" hint="A username, email or team that answers for this contract."><Input aria-label="Owner" value={d.owner} wrapperClassName="w-full" onChange={(e) => set({ owner: e.target.value })} /></Field>
          <Field label="Description"><TextArea aria-label="Description" value={d.description} onChange={(e) => set({ description: e.target.value })} /></Field>
        </div>
      </Card>
      <Card title="Schema" hint="Columns the table promises, in order. A removed column or a type or nullability change is a breaking change for readers." icon={<Table2 />} hue="cyan">
        <SchemaEditor value={d.schema} onChange={(schema) => set({ schema })} />
        <div className="mt-3">
          <Check checked={d.allow_additional_columns} onChange={(v) => set({ allow_additional_columns: v })}>Allow additional columns (new columns are not reported as drift)</Check>
        </div>
      </Card>
      <Card title="Freshness SLA" hint="How old the newest value of a date or timestamp column may be." icon={<Clock />} hue="amber">
        <div className="flex flex-wrap items-center gap-2">
          <Check checked={!!d.freshness_sla} onChange={(on) => set({ freshness_sla: on ? { column: timeColumns[0]?.name ?? "", max_age_hours: 24 } : null })}>Require fresh data</Check>
          {d.freshness_sla && (
            <>
              <Select aria-label="Freshness column" className="w-[200px]" value={d.freshness_sla.column} placeholder="Column" options={names.map((n) => ({ value: n, label: n }))}
                onChange={(column) => set({ freshness_sla: { ...d.freshness_sla!, column } })} />
              <span className="text-[var(--muted)]">newest value at most</span>
              <Input aria-label="Maximum age in hours" type="number" min={0} step="any" value={d.freshness_sla.max_age_hours} wrapperClassName="w-[110px]"
                onChange={(e) => set({ freshness_sla: { ...d.freshness_sla!, max_age_hours: Number(e.target.value) } })} />
              <span className="text-[var(--muted)]">hours old</span>
            </>
          )}
        </div>
      </Card>
      <Card title="Expectations" hint="Checks on the data, evaluated with every contract check. Errors make the contract breaking, warnings make it drift." icon={<ListChecks />} hue="emerald">
        <ExpectationsEditor value={d.expectations} columns={d.schema} onChange={(expectations) => set({ expectations })} />
      </Card>
      <Card title="Check schedule" hint="Active contracts are checked on this schedule, as the table owner. Cron fields: minute hour day-of-month month day-of-week." icon={<CalendarClock />} hue="violet">
        <div className="flex flex-wrap items-center gap-2">
          <Select aria-label="Schedule preset" className="w-[240px]" value={SCHEDULES.some((s) => s.value === (d.schedule ?? "")) ? (d.schedule ?? "") : "custom"}
            options={[...SCHEDULES, { value: "custom", label: "Custom cron expression" }]}
            onChange={(v) => set({ schedule: v === "custom" ? (d.schedule || DEFAULT_SCHEDULE) : v })} />
          <Input aria-label="Cron expression" placeholder="Cron expression" value={d.schedule ?? ""} className="mono" wrapperClassName="w-[180px]" onChange={(e) => set({ schedule: e.target.value })} />
          <Input aria-label="Time zone" placeholder="Time zone" value={d.timezone} wrapperClassName="w-[180px]" onChange={(e) => set({ timezone: e.target.value })} />
        </div>
      </Card>
      <Card title="Other consumers" hint="Readers lineage cannot see (an external report, another team). Readers found in lineage are added automatically." icon={<Users />} hue="rose">
        <div className="flex flex-col gap-2">
          {d.consumers_manual.map((m, i) => (
            <div key={i} className="flex flex-wrap items-center gap-2">
              <Input aria-label="Consumer name" placeholder="Name" value={m.name} wrapperClassName="w-[220px]" onChange={(e) => set({ consumers_manual: d.consumers_manual.map((x, j) => (j === i ? { ...x, name: e.target.value } : x)) })} />
              <Input aria-label="Consumer contact" placeholder="Contact" value={m.contact} wrapperClassName="w-[220px]" onChange={(e) => set({ consumers_manual: d.consumers_manual.map((x, j) => (j === i ? { ...x, contact: e.target.value } : x)) })} />
              <Input aria-label="Consumer note" placeholder="Note" value={m.note} wrapperClassName="w-[280px]" onChange={(e) => set({ consumers_manual: d.consumers_manual.map((x, j) => (j === i ? { ...x, note: e.target.value } : x)) })} />
              <IconButton label="Remove consumer" icon={<Trash2 />} onClick={() => set({ consumers_manual: d.consumers_manual.filter((_, j) => j !== i) })} />
            </div>
          ))}
          <div><Button icon={<Plus />} onClick={() => set({ consumers_manual: [...d.consumers_manual, { name: "", contact: "", note: "" }] })}>Add consumer</Button></div>
        </div>
      </Card>
      {existing && (
        <Card title="Change note" icon={<MessageSquareText />} hue="blue">
          <Input aria-label="Change note" placeholder="What changed and why (shown in the version history)" value={d.change_note} maxLength={500} wrapperClassName="w-full max-w-[720px]" onChange={(e) => set({ change_note: e.target.value })} />
        </Card>
      )}
      <div className="flex gap-2">
        <Button variant="primary" loading={busy} onClick={() => void save()}>{existing ? "Save changes" : "Create contract"}</Button>
        <Button onClick={onCancel} disabled={busy}>Cancel</Button>
      </div>
    </div>
  );
}
