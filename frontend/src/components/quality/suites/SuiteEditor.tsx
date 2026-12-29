// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState } from "react";
import { Pencil, Plus, Sparkles, Trash2 } from "lucide-react";
import { Badge, Button, Dialog, Field, IconButton, Input, Select, Spinner, toast } from "@/components/shell";
import { cat, enc, type Overview } from "@/components/catalog/api";
import { Check } from "@/components/admin/ui";
import { TablePicker, send } from "../shared";
import { ExpectationForm, type ColumnInfo } from "./ExpectationForm";
import { SuggestDialog } from "./SuggestDialog";
import { CRON_PRESETS, TYPE_LABEL, describe, type Expectation, type Suite, type SuiteBody } from "./model";
import { useAccess } from "./access";

type Prefill = { table: string; expectations: Expectation[] };

/** Create or edit a suite. `initial` edits an existing suite; `prefill` starts a new one (for example from suggested checks). */
export function SuiteEditor({ initial, prefill, onClose, onSaved }: { initial?: Suite | null; prefill?: Prefill; onClose: () => void; onSaved: (s: Suite) => void }) {
  const { canSql } = useAccess();
  const [name, setName] = useState(initial?.name ?? "");
  const [description, setDescription] = useState(initial?.description ?? "");
  const [table, setTable] = useState(initial?.table_fqn ?? prefill?.table ?? "");
  const [defs, setDefs] = useState<Expectation[]>(initial?.expectations ?? prefill?.expectations ?? []);
  const [adding, setAdding] = useState<{ index: number | null } | null>(null);
  const [suggest, setSuggest] = useState(false);
  const preset = !initial?.cron ? "" : CRON_PRESETS.some((p) => p.value === initial.cron) ? initial.cron : "custom";
  const [choice, setChoice] = useState(preset);
  const [cron, setCron] = useState(initial?.cron ?? "");
  const [timezone, setTimezone] = useState(initial?.timezone ?? "UTC");
  const [notify, setNotify] = useState(initial?.notify ?? true);
  const [sample, setSample] = useState(initial?.sample_rows ? String(initial.sample_rows) : "");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const [catalog, schema, tbl] = table.split(".");
  const [columns, setColumns] = useState<ColumnInfo[] | null>(null);
  useEffect(() => {
    if (!tbl) return;
    let live = true;
    cat<Overview>(`/table/${enc(catalog)}/${enc(schema)}/${enc(tbl)}`).then(
      (o) => live && setColumns(o.columns.map((c) => ({ name: c.name, type: c.type }))),
      () => live && setColumns([]),
    );
    return () => { live = false; };
  }, [catalog, schema, tbl]);
  const cols = tbl ? columns : [];

  const cronValue = choice === "custom" ? cron.trim() : choice;

  async function save() {
    if (!name.trim()) { setProblem("Give the suite a name."); return; }
    if (!initial && !table) { setProblem("Choose the table to check."); return; }
    if (defs.length === 0) { setProblem("Add at least one check."); return; }
    if (choice === "custom" && !cronValue) { setProblem("Enter a cron expression or choose a preset."); return; }
    const rows = sample.trim() === "" ? null : Number(sample);
    if (rows !== null && !Number.isInteger(rows)) { setProblem("Sample size must be a whole number of rows."); return; }
    const body: SuiteBody = {
      name: name.trim(), description: description.trim(), expectations: defs, sample_rows: rows, cron: cronValue || null,
      timezone: timezone.trim() || "UTC", paused: initial?.paused ?? false, notify,
    };
    setBusy(true);
    setProblem(null);
    try {
      const saved = initial
        ? await send<Suite>("PUT", `/api/quality/suites/${initial.id}`, body)
        : await send<Suite>("POST", "/api/quality/suites", { ...body, table });
      toast.success(initial ? "Suite updated" : "Suite created");
      onSaved(saved);
    } catch (e) {
      setProblem(e instanceof Error ? e.message : "Could not save the suite");
    } finally {
      setBusy(false);
    }
  }

  const editing = adding && adding.index !== null ? defs[adding.index] : null;

  return (
    <Dialog title={initial ? "Edit suite" : "New expectation suite"} width={760} onClose={onClose}
      description="A suite is a set of checks on one table. Run it by hand, on a schedule or as a job task."
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" onClick={save} loading={busy}>{initial ? "Save changes" : "Create suite"}</Button></>}>
      <div className="flex flex-col gap-4">
        <div className="grid grid-cols-2 gap-3">
          <Field label="Name" required><Input wrapperClassName="w-full" maxLength={120} value={name} onChange={(e) => setName(e.target.value)} /></Field>
          <Field label="Table" required>
            {initial ? <div className="mono flex h-8 items-center truncate text-[13px]">{initial.table_fqn}</div>
              : <TablePicker value={table} onChange={(t) => { setTable(t); setColumns(null); }} className="w-full" />}
          </Field>
        </div>
        <Field label="Description"><Input wrapperClassName="w-full" maxLength={500} value={description} onChange={(e) => setDescription(e.target.value)} /></Field>

        <div>
          <div className="mb-2 flex flex-wrap items-center gap-2">
            <div className="text-[13px] font-semibold">Checks</div>
            <Badge>{defs.length}</Badge>
            <div className="flex-1" />
            <Button size="sm" icon={<Sparkles />} disabled={!tbl} onClick={() => setSuggest(true)}>Suggest checks</Button>
            <Button size="sm" icon={<Plus />} disabled={!tbl || cols === null} onClick={() => setAdding({ index: null })}>Add check</Button>
          </div>
          {tbl && cols === null && <div className="flex items-center gap-2 py-2 text-[var(--muted)]"><Spinner size={14} /> Reading the table columns</div>}
          {adding && cols && (
            <div className="mb-3">
              <ExpectationForm columns={cols} initial={editing} canSql={canSql} onCancel={() => setAdding(null)}
                onSubmit={(e) => { setDefs((cur) => (adding.index === null ? [...cur, e] : cur.map((x, i) => (i === adding.index ? e : x)))); setAdding(null); }} />
            </div>
          )}
          {defs.length === 0 && !adding ? (
            <div className="rounded-lg border border-dashed border-[var(--divider)] px-4 py-6 text-center text-[var(--muted)]">No checks yet. Add one, or let the profiler suggest checks from the data.</div>
          ) : (
            <ul className="divide-y divide-[var(--divider)] rounded-lg border border-[var(--divider)]">
              {defs.map((e, i) => (
                <li key={e.id || i} className="flex items-center gap-3 px-3 py-2">
                  <Badge tone={e.severity === "error" ? "err" : "warn"}>{e.severity === "error" ? "Error" : "Warning"}</Badge>
                  <div className="min-w-0 flex-1">
                    <div className="truncate">{describe(e)}{e.mostly ? ` (at least ${Math.round(e.mostly * 100)}% of rows)` : ""}</div>
                    <div className="truncate text-[12px] text-[var(--muted)]">{TYPE_LABEL[e.type]}{e.description ? `: ${e.description}` : ""}</div>
                  </div>
                  <IconButton label="Edit check" icon={<Pencil />} size="sm" onClick={() => setAdding({ index: i })} />
                  <IconButton label="Remove check" icon={<Trash2 />} size="sm" onClick={() => setDefs((cur) => cur.filter((_, j) => j !== i))} />
                </li>
              ))}
            </ul>
          )}
        </div>

        <div className="grid grid-cols-2 gap-3">
          <Field label="Schedule">
            <Select<string> value={choice} aria-label="Schedule" className="w-full" onChange={setChoice} options={CRON_PRESETS} />
          </Field>
          <Field label="Time zone" hint="IANA name, for example Europe/Berlin.">
            <Input wrapperClassName="w-full" value={timezone} disabled={!choice} onChange={(e) => setTimezone(e.target.value)} />
          </Field>
        </div>
        {choice === "custom" && (
          <Field label="Cron expression" hint="Five fields: minute hour day-of-month month day-of-week.">
            <Input wrapperClassName="w-full" className="mono" spellCheck={false} value={cron} placeholder="*/15 * * * *" onChange={(e) => setCron(e.target.value)} />
          </Field>
        )}
        <div className="grid grid-cols-2 gap-3">
          <Field label="Sample size (rows)" hint="Column checks read up to this many rows (1,000 to 500,000, default 100,000). Row count, freshness and custom SQL always use the whole table.">
            <Input wrapperClassName="w-full" inputMode="numeric" placeholder="100000" value={sample} onChange={(e) => setSample(e.target.value)} />
          </Field>
          <div className="flex flex-col gap-1">
            <span className="font-medium">Alerts</span>
            <div className="flex min-h-8 items-center"><Check checked={notify} onChange={setNotify}>Notify the owner when the suite starts failing</Check></div>
          </div>
        </div>
        {problem && <div role="alert" className="whitespace-pre-wrap break-words text-[12px] text-[var(--err)]">{problem}</div>}
      </div>
      {suggest && tbl && (
        <SuggestDialog table={table} onClose={() => setSuggest(false)}
          onPick={(picked) => { setDefs((cur) => [...cur, ...picked]); setSuggest(false); toast.success(`${picked.length} check${picked.length === 1 ? "" : "s"} added`); }} />
      )}
    </Dialog>
  );
}
