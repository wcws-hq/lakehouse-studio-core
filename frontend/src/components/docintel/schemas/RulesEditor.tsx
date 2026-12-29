// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useId } from "react";
import { ArrowDown, ArrowUp, Plus, Trash2 } from "lucide-react";
import { Badge, Button, Field, IconButton, Input, Menu, Select, type MenuEntry } from "@/components/shell";
import { CheckToggle } from "@/components/ml/ui";
import type { FieldSpec, RuleSpec } from "../types";
import { Block, ChipsInput, NumberInput } from "./controls";
import { newRule, ruleAllowed } from "./fieldModel";
import { RegexTester } from "./RegexTester";

type Kind = RuleSpec["kind"];

const KINDS: { kind: Kind; label: string; hint: string }[] = [
  { kind: "regex", label: "Regular expression", hint: "Match a pattern in the text and return a capture group" },
  { kind: "anchor", label: "Label anchor", hint: "Find a label and take what follows it" },
  { kind: "key_value", label: "Label and value", hint: "Read Label: value lines and table rows that start with a label" },
  { kind: "table_cell", label: "Table cell", hint: "Read one cell by its row label and column header" },
  { kind: "table_column", label: "Table columns", hint: "Fill an array: every body row of a matching table becomes one entry" },
];
const KIND_LABEL: Record<Kind, string> = Object.fromEntries(KINDS.map((k) => [k.kind, k.label])) as Record<Kind, string>;

const TAKE: { value: NonNullable<RuleSpec["take"]>; label: string }[] = [
  { value: "rest_of_line", label: "The rest of the line" },
  { value: "next_line", label: "The next line" },
  { value: "token", label: "The next word" },
  { value: "number", label: "The next number" },
  { value: "amount", label: "The next amount" },
  { value: "date", label: "The next date" },
];

const ORDINALS = ["First", "Second", "Third", "Fourth", "Fifth"];

function OccurrenceSelect({ value, onChange, disabled }: { value: RuleSpec["occurrence"]; onChange: (v: number | "last") => void; disabled?: boolean }) {
  const current = value ?? 1;
  const options = [...ORDINALS.map((label, i) => ({ value: String(i + 1), label })), { value: "last", label: "Last" }];
  if (typeof current === "number" && current > ORDINALS.length) options.splice(ORDINALS.length, 0, { value: String(current), label: `Number ${current}` });
  return <Select value={String(current)} disabled={disabled} aria-label="Which occurrence" className="w-full" options={options} onChange={(v) => onChange(v === "last" ? "last" : Number(v))} />;
}

function RuleBody({ field, rule, onChange, disabled }: { field: FieldSpec; rule: RuleSpec; onChange: (patch: Partial<RuleSpec>) => void; disabled?: boolean }) {
  const flags = rule.flags ?? "";
  const toggleFlag = (f: string) => onChange({ flags: flags.includes(f) ? flags.replace(f, "") : flags + f });

  switch (rule.kind) {
    case "regex":
      return (
        <div className="flex flex-col gap-3">
          <Field label="Pattern" hint="Python syntax. A capture group marks the part to return.">
            <Input value={rule.pattern ?? ""} disabled={disabled} onChange={(e) => onChange({ pattern: e.target.value })} className="font-mono" spellCheck={false} wrapperClassName="w-full" placeholder="invoice\s*#\s*(\w+)" />
          </Field>
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Group" hint="A number or a name. Empty: the first group, or the whole match.">
              <Input value={rule.group ?? ""} disabled={disabled} wrapperClassName="w-full" className="font-mono" placeholder="1"
                onChange={(e) => { const t = e.target.value.trim(); onChange({ group: t === "" ? null : /^\d+$/.test(t) ? Number(t) : t }); }} />
            </Field>
            <Field label="Which match"><OccurrenceSelect value={rule.occurrence} disabled={disabled} onChange={(occurrence) => onChange({ occurrence })} /></Field>
          </div>
          <div role="group" aria-label="Flags" className="flex flex-wrap items-center gap-2">
            <span className="text-[12px] text-[var(--muted)]">Flags</span>
            <CheckToggle checked={flags.includes("i")} onChange={() => !disabled && toggleFlag("i")}>Ignore case</CheckToggle>
            <CheckToggle checked={flags.includes("m")} onChange={() => !disabled && toggleFlag("m")}>^ and $ per line</CheckToggle>
            <CheckToggle checked={flags.includes("s")} onChange={() => !disabled && toggleFlag("s")}>Dot matches line breaks</CheckToggle>
          </div>
          <RegexTester label="Rule pattern" pattern={rule.pattern ?? ""} flags={flags} group={rule.group} occurrence={rule.occurrence} />
        </div>
      );
    case "anchor":
    case "key_value":
      return (
        <div className="flex flex-col gap-3">
          <Block label="Labels" hint="Text that appears next to the value, any one of them, without regard to case.">
            <ChipsInput label="labels" values={rule.labels ?? []} disabled={disabled} onChange={(labels) => onChange({ labels })} placeholder="Invoice date, Date of issue" />
          </Block>
          <div className="grid gap-3 sm:grid-cols-2">
            {rule.kind === "anchor" && (
              <Field label="Take">
                <Select value={rule.take ?? "rest_of_line"} disabled={disabled} aria-label="What to take after the label" className="w-full" options={TAKE} onChange={(take) => onChange({ take })} />
              </Field>
            )}
            <Field label="Which match"><OccurrenceSelect value={rule.occurrence} disabled={disabled} onChange={(occurrence) => onChange({ occurrence })} /></Field>
          </div>
        </div>
      );
    case "table_cell":
      return (
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Row label" hint="The text of the row's first cell."><Input value={rule.row_label ?? ""} disabled={disabled} wrapperClassName="w-full" onChange={(e) => onChange({ row_label: e.target.value })} placeholder="Total" /></Field>
          <Field label="Column header" hint="The header of the column to read."><Input value={rule.column ?? ""} disabled={disabled} wrapperClassName="w-full" onChange={(e) => onChange({ column: e.target.value })} placeholder="Amount" /></Field>
        </div>
      );
    case "table_column": {
      const columns = rule.columns ?? {};
      const names = field.fields.map((f) => f.name).filter(Boolean);
      const extra = Object.keys(columns).filter((k) => !names.includes(k));
      const aliases = (name: string) => { const v = columns[name]; return Array.isArray(v) ? v : v ? [v] : []; };
      const set = (name: string, headers: string[]) => {
        const next = { ...columns };
        if (headers.length === 0) delete next[name]; else next[name] = headers;
        onChange({ columns: next });
      };
      return (
        <div className="flex flex-col gap-3">
          <p className="text-[12px] text-[var(--muted)]">For each column of the array, list the table headers that can mean it. The table whose headers match best is used.</p>
          {names.length === 0 && <p className="text-[12px] text-[var(--warn)]">Add columns to this array first.</p>}
          {names.map((name) => (
            <Block key={name} label={name}><ChipsInput label={`headers for ${name}`} values={aliases(name)} disabled={disabled} onChange={(h) => set(name, h)} placeholder="Header text, press Enter" /></Block>
          ))}
          {extra.map((name) => (
            <Block key={name} label={name} hint="This is not a column of the array any more.">
              <div className="flex items-center gap-2"><span className="min-w-0 flex-1 truncate text-[12px] text-[var(--muted)]">{aliases(name).join(", ")}</span><Button size="sm" disabled={disabled} onClick={() => set(name, [])}>Remove</Button></div>
            </Block>
          ))}
          <Field label={`Minimum header match: ${Math.round((rule.min_match ?? 0.6) * 100)}%`} hint="The share of mapped columns a table must have to be used.">
            <input type="range" min={0} max={1} step={0.05} value={rule.min_match ?? 0.6} disabled={disabled} aria-label="Minimum header match" className="w-full accent-[var(--accent)]" onChange={(e) => onChange({ min_match: Number(e.target.value) })} />
          </Field>
        </div>
      );
    }
  }
}

/** The deterministic rules of one field: they run without a model, the first one that finds a value wins, and each carries the confidence it starts with. */
export function RulesEditor({ field, onChange, disabled }: { field: FieldSpec; onChange: (rules: RuleSpec[]) => void; disabled?: boolean }) {
  const uid = useId();
  const rules = field.rules;
  const setRule = (i: number, patch: Partial<RuleSpec>) => onChange(rules.map((r, k) => (k === i ? { ...r, ...patch } : r)));
  const move = (i: number, d: -1 | 1) => { const n = [...rules]; [n[i], n[i + d]] = [n[i + d], n[i]]; onChange(n); };
  const allowed = KINDS.filter((k) => ruleAllowed(field, k.kind));
  const items: MenuEntry[] = allowed.map((k) => ({ label: k.label, description: k.hint, onSelect: () => onChange([...rules, newRule(k.kind)]) }));

  if (field.type === "object") return <p className="text-[12px] text-[var(--muted)]">An object has no rules of its own. Give rules to its properties.</p>;
  if (field.type === "array" && field.item_type !== null) return <p className="text-[12px] text-[var(--muted)]">Rules fill arrays of objects. Switch the items to objects to map a table.</p>;

  return (
    <div className="flex flex-col gap-3">
      {rules.length === 0 && <p className="text-[12px] text-[var(--muted)]">No rules. The field is read by the model only. Rules find values without one and make runs repeatable.</p>}
      {rules.map((r, i) => (
        <div key={i} className="flex flex-col gap-3 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3">
          <div className="flex items-center gap-2">
            <Badge tone="info">{i + 1}</Badge>
            <span className="min-w-0 flex-1 truncate font-medium">{KIND_LABEL[r.kind]}</span>
            <IconButton size="sm" label="Move rule up" icon={<ArrowUp />} disabled={disabled || i === 0} onClick={() => move(i, -1)} />
            <IconButton size="sm" label="Move rule down" icon={<ArrowDown />} disabled={disabled || i === rules.length - 1} onClick={() => move(i, 1)} />
            <IconButton size="sm" label="Remove rule" icon={<Trash2 />} disabled={disabled} onClick={() => onChange(rules.filter((_, k) => k !== i))} />
          </div>
          <RuleBody field={field} rule={r} disabled={disabled} onChange={(patch) => setRule(i, patch)} />
          <div className="grid gap-3 border-t border-[var(--divider)] pt-3 sm:grid-cols-2">
            <Field label="Only on page" hint="Empty: every page.">
              <NumberInput label="Only on page" min={1} step={1} value={r.page ?? null} disabled={disabled} onChange={(page) => setRule(i, { page: page === null ? null : Math.max(1, Math.round(page)) })} />
            </Field>
            <div className="flex flex-col gap-1">
              <label htmlFor={`${uid}-conf-${i}`} className="font-medium">Prior confidence: {Math.round((r.confidence ?? 0.9) * 100)}%</label>
              <input id={`${uid}-conf-${i}`} type="range" min={0} max={1} step={0.01} value={r.confidence ?? 0.9} disabled={disabled} className="w-full accent-[var(--accent)]"
                onChange={(e) => setRule(i, { confidence: Number(e.target.value) })} />
              <span className="text-[12px] text-[var(--muted)]">How much to trust this rule before reviews calibrate it.</span>
            </div>
          </div>
        </div>
      ))}
      <div>
        <Menu align="start" disabled={disabled || allowed.length === 0} trigger={<Button icon={<Plus />} disabled={disabled || allowed.length === 0}>Add rule</Button>} items={items} />
      </div>
    </div>
  );
}
