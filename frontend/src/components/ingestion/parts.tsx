// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { LearnMore } from "@/components/help/LearnMore";
import { RetryPolicyEditor, type RetryPolicy } from "@/components/retry/RetryPolicyEditor";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { ChevronDown, CircleAlert, CircleCheck, Info, Plus, TriangleAlert, X } from "lucide-react";
import { api } from "@/app/lib";
import { Button, Chip, Field, IconButton, Input, Popover, Select, cx } from "@/components/shell";
import { TARGET_ENGINES, describeSchedule, type EngineInfo, type Mode, type Schedule, type Target, type TargetCheck } from "./types";

/**
 * A titled block of form controls. By default it is a card on the panel surface; `plain` drops the card for blocks that already sit
 * inside one (the steps of the database and REST wizards).
 */
export function Section({ title, hint, children, right, className, plain }: { title?: string; hint?: ReactNode; children: ReactNode; right?: ReactNode; className?: string; plain?: boolean }) {
  return (
    <section className={cx("space-y-3", plain ? "border-t border-[var(--divider)] pt-5" : "rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4 shadow-[var(--shadow-card)]", className)}>
      {(title || right) && (
        <div className="flex items-start justify-between gap-4">
          <div>
            {title && <h3 className="text-[13px] font-semibold leading-5">{title}</h3>}
            {hint && <p className="text-[12px] leading-4 text-[var(--muted)]">{hint}</p>}
          </div>
          {right}
        </div>
      )}
      {children}
    </section>
  );
}

export function Grid({ children, cols = 2 }: { children: ReactNode; cols?: 1 | 2 | 3 }) {
  return <div className={cx("grid gap-4", cols === 1 ? "grid-cols-1" : cols === 2 ? "grid-cols-1 md:grid-cols-2" : "grid-cols-1 md:grid-cols-3")}>{children}</div>;
}

/** On/off switch with a label and an optional line of explanation. */
export function Toggle({ checked, onChange, label, hint, disabled }: { checked: boolean; onChange: (v: boolean) => void; label: ReactNode; hint?: ReactNode; disabled?: boolean }) {
  return (
    <label className={cx("flex items-start gap-3", disabled ? "cursor-not-allowed opacity-50" : "cursor-pointer")}>
      <span className="relative mt-px inline-flex h-5 w-9 shrink-0">
        <input type="checkbox" role="switch" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} className="peer sr-only" />
        <span aria-hidden className="absolute inset-0 rounded-full border border-[var(--control-border)] bg-[var(--surface-4)] transition-colors peer-checked:border-transparent peer-checked:bg-[image:var(--grad-primary)] peer-focus-visible:shadow-[0_0_0_3px_var(--ring)]" />
        <span aria-hidden className="absolute left-0.5 top-0.5 size-4 rounded-full bg-white shadow transition-transform peer-checked:translate-x-4" />
      </span>
      <span>
        <span>{label}</span>
        {hint && <span className="block text-[12px] leading-4 text-[var(--muted)]">{hint}</span>}
      </span>
    </label>
  );
}

const NOTICE = {
  info: { icon: Info, color: "var(--accent-text)", bg: "var(--info-bg)", line: "var(--accent-line)" },
  warn: { icon: TriangleAlert, color: "var(--warn)", bg: "var(--warn-bg)", line: "var(--accent-5-line)" },
  ok: { icon: CircleCheck, color: "var(--ok)", bg: "var(--ok-bg)", line: "var(--accent-4-line)" },
  err: { icon: CircleAlert, color: "var(--err)", bg: "var(--err-bg)", line: "var(--accent-6-line)" },
};

/** A tinted message box: information, a warning, a success or an error. */
export function Notice({ tone = "info", children }: { tone?: "info" | "warn" | "ok" | "err"; children: ReactNode }) {
  const t = NOTICE[tone];
  return (
    <div role={tone === "err" ? "alert" : "status"} className="flex items-start gap-2 rounded-lg border px-3 py-2" style={{ borderColor: t.line, background: t.bg }}>
      <t.icon size={16} aria-hidden className="mt-0.5 shrink-0" style={{ color: t.color }} />
      <div className="min-w-0 flex-1">{children}</div>
    </div>
  );
}

/** One choice of a radio group, drawn as a selectable row that lights up when chosen. */
function OptionRow({ name, checked, onChange, label, help }: { name: string; checked: boolean; onChange: () => void; label: ReactNode; help: ReactNode }) {
  return (
    <label className={cx("flex cursor-pointer items-start gap-3 rounded-lg border px-3 py-2.5 transition-colors",
      checked ? "border-[var(--accent-line)] bg-[var(--accent-bg)]" : "border-[var(--line)] hover:border-[var(--line-strong)] hover:bg-[var(--hover)]")}>
      <input type="radio" name={name} checked={checked} onChange={onChange} className="mt-[3px] size-4 shrink-0 accent-[var(--accent)]" />
      <span>
        <span className="font-medium">{label}</span>
        <span className="block text-[12px] leading-4 text-[var(--muted)]">{help}</span>
      </span>
    </label>
  );
}

/** Edits a string map such as request parameters or headers. */
export function KeyValueEditor({ value, onChange, keyLabel = "Name", valueLabel = "Value" }:
  { value: Record<string, string>; onChange: (v: Record<string, string>) => void; keyLabel?: string; valueLabel?: string }) {
  const [rows, setRows] = useState<[string, string][]>(() => Object.entries(value));
  const commit = (next: [string, string][]) => {
    setRows(next);
    onChange(Object.fromEntries(next.filter(([k]) => k.trim() !== "").map(([k, v]) => [k.trim(), v])));
  };
  return (
    <div className="space-y-2">
      {rows.map(([k, v], i) => (
        <div key={i} className="flex items-center gap-2">
          <Input aria-label={keyLabel} wrapperClassName="w-1/3" placeholder={keyLabel} value={k} onChange={(e) => commit(rows.map((r, j) => (j === i ? [e.target.value, r[1]] : r)))} />
          <Input aria-label={valueLabel} wrapperClassName="flex-1" placeholder={valueLabel} value={v} onChange={(e) => commit(rows.map((r, j) => (j === i ? [r[0], e.target.value] : r)))} />
          <IconButton label="Remove" icon={<X />} onClick={() => commit(rows.filter((_, j) => j !== i))} />
        </div>
      ))}
      <Button size="sm" variant="link" icon={<Plus />} onClick={() => setRows([...rows, ["", ""]])}>Add {keyLabel.toLowerCase()}</Button>
    </div>
  );
}

/** Text input with a filtered list of known values. Any typed value is accepted, so a new schema name can be entered. */
function Combobox({ value, onChange, options, placeholder, invalid, "aria-label": aria, disabled }:
  { value: string; onChange: (v: string) => void; options: string[]; placeholder?: string; invalid?: boolean; "aria-label"?: string; disabled?: boolean }) {
  const [open, setOpen] = useState(false);
  const [cursor, setCursor] = useState(-1);
  const box = useRef<HTMLSpanElement>(null);
  const id = useId();
  const shown = options.filter((o) => o.toLowerCase().includes(value.trim().toLowerCase()));
  const pick = (o: string) => { onChange(o); setOpen(false); setCursor(-1); };
  return (
    <span ref={box} className="block">
      <Input aria-label={aria} role="combobox" aria-expanded={open} aria-controls={id} aria-autocomplete="list" disabled={disabled} invalid={invalid}
        value={value} placeholder={placeholder} autoComplete="off" spellCheck={false} wrapperClassName="w-full"
        onChange={(e) => { onChange(e.target.value); setOpen(true); setCursor(-1); }}
        onFocus={() => setOpen(true)}
        onBlur={() => setOpen(false)}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown") { e.preventDefault(); setOpen(true); setCursor((c) => Math.min(shown.length - 1, c + 1)); }
          else if (e.key === "ArrowUp") { e.preventDefault(); setCursor((c) => Math.max(0, c - 1)); }
          else if (e.key === "Enter" && open && cursor >= 0 && shown[cursor]) { e.preventDefault(); pick(shown[cursor]); }
          else if (e.key === "Escape" && open) { e.stopPropagation(); setOpen(false); }
        }}
        trailing={<ChevronDown size={16} />} />
      <Popover anchorRef={box} open={open && shown.length > 0} onClose={() => setOpen(false)} matchWidth ignore={[box]} className="max-h-[240px] overflow-auto py-1">
        <div id={id} role="listbox">
          {shown.map((o, i) => (
            <div key={o} role="option" aria-selected={o === value} onMouseDown={(e) => { e.preventDefault(); pick(o); }} onMouseEnter={() => setCursor(i)}
              className={cx("flex h-8 cursor-pointer items-center px-3", i === cursor && "bg-[var(--hover)]")}>{o}</div>
          ))}
        </div>
      </Popover>
    </span>
  );
}

export function useEngines() {
  const [engines, setEngines] = useState<EngineInfo[]>([]);
  useEffect(() => {
    api<{ engines: EngineInfo[] }>("/api/engines").then((d) => setEngines(d.engines.filter((e) => TARGET_ENGINES.includes(e.name)))).catch(() => setEngines([]));
  }, []);
  return engines;
}

function useSchemas(engine: string) {
  const [state, setState] = useState<{ engine: string; schemas: string[]; error: string | null } | null>(null);
  useEffect(() => {
    let alive = true;
    api<{ catalog: string; schema: string }[]>(`/api/catalog/schemas?engine=${engine}`)
      .then((rows) => alive && setState({ engine, schemas: [...new Set(rows.filter((r) => r.catalog !== "system" && r.catalog !== "temp").map((r) => r.schema))].sort(), error: null }))
      .catch((e: Error) => alive && setState({ engine, schemas: [], error: e.message }));
    return () => { alive = false; };
  }, [engine]);
  const current = state && state.engine === engine ? state : null;
  return { schemas: current?.schemas ?? [], error: current?.error ?? null, loading: current === null };
}

const IDENT = /^[A-Za-z_][A-Za-z0-9_]{0,62}$/;
const IDENT_HELP = "Start with a letter or underscore. Use letters, digits and underscores, up to 63 characters.";

/** Local checks on a destination name, so mistakes show before anything is sent. */
export function nameProblem(kind: "Schema" | "Table", v: string | null): string | null {
  if (!v) return kind === "Table" ? "Enter a table name" : "Enter a schema name";
  return IDENT.test(v) ? null : `${kind} name: ${IDENT_HELP}`;
}

/** What exists at the destination. Re-checked 300 ms after the engine, schema or table changes. */
export function useTargetCheck(target: Target, enabled = true): { check: TargetCheck | null; error: string | null } {
  const table = target.table;
  const [state, setState] = useState<{ key: string; check: TargetCheck | null; error: string | null } | null>(null);
  const key = `${target.engine}|${target.schema_name}|${table}`;
  const skip = !enabled || !table || nameProblem("Schema", target.schema_name) !== null || nameProblem("Table", table) !== null;
  useEffect(() => {
    if (skip) return;
    let alive = true;
    const t = setTimeout(() => {
      api<TargetCheck>(`/api/ingestion/targets/check?engine=${encodeURIComponent(target.engine)}&schema=${encodeURIComponent(target.schema_name)}&table=${encodeURIComponent(table ?? "")}`)
        .then((check) => alive && setState({ key, check, error: null }))
        .catch((e: Error) => alive && setState({ key, check: null, error: e.message }));
    }, 300);
    return () => { alive = false; clearTimeout(t); };
  }, [key, skip, target.engine, target.schema_name, table]);
  const current = !skip && state && state.key === key ? state : null;
  return { check: current?.check ?? null, error: current?.error ?? null };
}

const MODE_LABEL: Record<Mode, string> = { create: "Create new table", replace: "Overwrite existing table", append: "Append to existing table", merge: "Merge into existing table" };
const MODE_LABEL_PIPELINE: Record<Mode, string> = { create: "Create", replace: "Replace", append: "Append", merge: "Merge" };
const MODE_HELP: Record<Mode, string> = {
  create: "Creates the table. Fails if it already exists.",
  append: "Adds the new rows, and adds columns the data has and the table lacks.",
  replace: "Replaces the table with what this run reads. Incremental state is ignored, so every run reloads everything.",
  merge: "Updates rows with a matching key and inserts the rest. Needs key columns.",
};

function ModeRadios({ modes, value, onChange, labels = "table", stacked }: { modes: Mode[]; value: Mode; onChange: (m: Mode) => void; labels?: "table" | "pipeline"; stacked?: boolean }) {
  const name = useId();
  return (
    <div role="radiogroup" aria-label="Load mode" className={cx("grid gap-2", !stacked && "sm:grid-cols-2")}>
      {modes.map((m) => <OptionRow key={m} name={name} checked={value === m} onChange={() => onChange(m)} label={(labels === "table" ? MODE_LABEL : MODE_LABEL_PIPELINE)[m]} help={MODE_HELP[m]} />)}
    </div>
  );
}

/** Message under the table name: validation first, then what the check found at the destination. */
export function targetNote(target: Target, check: TargetCheck | null, error: string | null): { tone: "err" | "info"; text: string } | null {
  if (target.table) {
    const bad = nameProblem("Schema", target.schema_name) ?? nameProblem("Table", target.table);
    if (bad) return { tone: "err", text: bad };
  }
  if (error) return { tone: "err", text: error };
  if (!check || !target.table) return null;
  if (!check.valid) return { tone: "err", text: check.message ?? "Invalid name" };
  const path = `${target.schema_name}.${target.table}`;
  if (target.mode === "create" && check.table_exists) return { tone: "err", text: `${path} already exists. Pick another name, or choose overwrite or append.` };
  if (target.mode !== "create" && !check.table_exists) return { tone: "info", text: `${path} does not exist yet. It will be created.` };
  if (check.table_exists && target.mode === "replace") return { tone: "info", text: `${path} has ${check.columns.length} columns and will be replaced.` };
  if (check.table_exists) return { tone: "info", text: `${path} exists with ${check.columns.length} columns.` };
  return null;
}

export function TargetPicker({ kind, value, onChange, columns, check, checkError, hideEngine, stacked, allowCreate = true }:
  { allowCreate?: boolean; kind: string; value: Target; onChange: (t: Target) => void; columns?: string[]; check?: TargetCheck | null; checkError?: string | null; hideEngine?: boolean; stacked?: boolean }) {
  const engines = useEngines();
  const { schemas, error } = useSchemas(value.engine);
  const isDb = kind === "database";
  const modes: Mode[] = kind === "upload" ? (allowCreate ? ["create", "replace", "append", "merge"] : ["replace", "append", "merge"]) : ["append", "replace", "merge"];
  const info = engines.find((e) => e.name === value.engine);
  const set = (p: Partial<Target>) => onChange({ ...value, ...p });
  const note = isDb ? null : targetNote(value, check ?? null, checkError ?? null);
  const schemaBad = value.schema_name ? nameProblem("Schema", value.schema_name) : "Enter a schema name";
  return (
    <div className="space-y-4">
      <Grid cols={stacked ? 1 : hideEngine ? 2 : 3}>
        {!hideEngine && (
          <Field label="Engine" hint={info && info.status !== "ready" ? `${info.status}: ${info.detail}` : undefined}>
            <Select aria-label="Engine" value={value.engine} onChange={(v) => set({ engine: v })}
              options={(engines.length ? engines : TARGET_ENGINES.map((n) => ({ name: n, label: n }))).map((e) => ({ value: e.name, label: e.label ?? e.name }))} />
          </Field>
        )}
        <Field label="Schema" error={schemaBad ?? undefined} hint={error ?? "Pick an existing schema or type a new one. It is created if missing."}>
          <Combobox aria-label="Schema" value={value.schema_name} onChange={(v) => set({ schema_name: v.trim() })} options={schemas} placeholder="main" invalid={!!schemaBad} />
        </Field>
        {isDb ? (
          <Field label="Table name prefix" hint="Optional. Each source table lands as prefix + its name.">
            <Input value={value.prefix} onChange={(e) => set({ prefix: e.target.value.trim() })} placeholder="raw_" />
          </Field>
        ) : (
          <Field label="Table" error={note?.tone === "err" ? note.text : undefined} hint={note?.tone === "info" ? note.text : "Letters, digits and underscores. Stored in lowercase."}>
            <Input aria-label="Table" value={value.table ?? ""} onChange={(e) => set({ table: e.target.value.trim() })} placeholder="orders" invalid={note?.tone === "err"} />
          </Field>
        )}
      </Grid>
      <div>
        <div className="mb-2 font-semibold">{kind === "upload" ? "Write mode" : "Mode"}</div>
        <ModeRadios modes={modes} value={value.mode} onChange={(mode) => set({ mode })} labels={kind === "upload" ? "table" : "pipeline"} stacked={stacked} />
      </div>
      {value.mode === "merge" && !isDb && (
        <Field label="Key columns" hint="Rows with the same key values are updated.">
          {columns && columns.length > 0 ? (
            <div className="flex flex-wrap gap-2">
              {columns.map((c) => <Chip key={c} selected={value.keys.includes(c)} onClick={() => set({ keys: value.keys.includes(c) ? value.keys.filter((k) => k !== c) : [...value.keys, c] })}>{c}</Chip>)}
            </div>
          ) : (
            <Input value={value.keys.join(", ")} onChange={(e) => set({ keys: e.target.value.split(",").map((k) => k.trim()).filter(Boolean) })} placeholder="id, region" />
          )}
        </Field>
      )}
      {value.mode === "merge" && isDb && <p className="text-[12px] text-[var(--muted)]">Merge uses the key columns set for each table in the Source step.</p>}
    </div>
  );
}

const INTERVALS: [string, number][] = [["15 seconds", 15], ["30 seconds", 30], ["1 minute", 60], ["5 minutes", 300], ["15 minutes", 900], ["1 hour", 3600], ["6 hours", 21600], ["1 day", 86400]];

export function SchedulePicker({ value, onChange }: { value: Schedule | null; onChange: (s: Schedule | null) => void }) {
  const mode = value === null ? "manual" : value.type;
  const base: Schedule = { type: "interval", seconds: 300, cron: "0 * * * *", timezone: "UTC", enabled: true };
  const group = useId();
  const options = [["manual", "Manual", "Runs only when you start it."], ["interval", "Every interval", "Runs again a fixed time after the start of the last run."], ["cron", "Cron expression", "Runs on a cron schedule in a time zone."]] as const;
  return (
    <div className="space-y-4">
      <div role="radiogroup" aria-label="Trigger" className="space-y-2">
        {options.map(([m, label, help]) => (
          <OptionRow key={m} name={group} checked={mode === m} label={label} help={help}
            onChange={() => onChange(m === "manual" ? null : { ...base, ...(value ?? {}), type: m, enabled: true, seconds: value?.seconds ?? 300, cron: value?.cron ?? "0 * * * *" })} />
        ))}
      </div>
      {value?.type === "interval" && (
        <Field label="Run every">
          <Select aria-label="Run every" className="w-48" value={String(value.seconds)} onChange={(v) => onChange({ ...value, seconds: Number(v) })}
            options={[...INTERVALS.map(([label, s]) => ({ value: String(s), label })), ...(INTERVALS.some(([, s]) => s === value.seconds) ? [] : [{ value: String(value.seconds), label: describeSchedule({ ...value, enabled: true }).replace(/^Every /, "") }])]} />
        </Field>
      )}
      {value?.type === "cron" && (
        <Grid>
          <Field label="Cron expression" hint="Five fields: minute hour day-of-month month day-of-week. For example */10 * * * *.">
            <Input className="mono" value={value.cron ?? ""} onChange={(e) => onChange({ ...value, cron: e.target.value })} />
          </Field>
          <Field label="Time zone"><Input value={value.timezone} onChange={(e) => onChange({ ...value, timezone: e.target.value })} /></Field>
        </Grid>
      )}
      {value && <Toggle checked={value.enabled} onChange={(enabled) => onChange({ ...value, enabled })} label="Schedule enabled" hint="Turn off to keep the schedule but stop automatic runs." />}
      {value && <p className="text-[12px] text-[var(--muted)]">Scheduled runs happen while the API server is running. A run that was due while it was stopped starts when it comes back.</p>}
    </div>
  );
}

/** The retry policy and the retry notification switch, shared by every pipeline form. The editor shows its own validation errors. */
export function RetrySection({ retry, onRetry, notify, onNotify, plain }: { retry: RetryPolicy; onRetry: (r: RetryPolicy) => void; notify: boolean; onNotify: (v: boolean) => void; plain?: boolean }) {
  return (
    <Section plain={plain} title="Retries" hint={<>What happens when a run fails. Each attempt re-runs the whole load. <LearnMore doc="ingestion" anchor="retries" /></>}>
      <RetryPolicyEditor value={retry} onChange={onRetry} idPrefix="pipeline-retry" />
      <Toggle checked={notify} onChange={onNotify} label="Notify me on each retry" hint="Without this, you are only notified when all attempts have failed." disabled={retry.max_attempts <= 1} />
    </Section>
  );
}

export function fmtBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} MB`;
  return `${(n / 1024 ** 3).toFixed(2)} GB`;
}
