// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Chip, Input, Select, TextArea } from "@/components/shell";
import { isMoney, moneyInput, parseMoney } from "../ui";
import { isRec } from "./metrics";
import { valueText } from "./shared";
import type { EvalExample, FieldSpec } from "../types";

/** What a person has typed as the expected answers of one document. */
export type ExpectedDraft = {
  labels: string[];
  /** Text of each schema field by name; an empty string means "not expected". */
  values: Record<string, string>;
  /** Values of fields the schema does not list, carried over from JSON so switching modes loses nothing. */
  extra: Record<string, unknown>;
  mode: "form" | "json";
  json: string;
  notes: string;
};

export function blankDraft(hasSchema: boolean): ExpectedDraft {
  return { labels: [], values: {}, extra: {}, mode: hasSchema ? "form" : "json", json: "{}", notes: "" };
}

function parseValue(spec: FieldSpec, text: string): { value?: unknown; error?: string } {
  const t = text.trim();
  if (t === "") return {};
  switch (spec.type) {
    case "number": {
      const n = Number(t.replace(/,/g, ""));
      return Number.isNaN(n) ? { value: t } : { value: n };
    }
    case "currency": {
      const m = parseMoney(t);
      return m === null ? { error: `${spec.name} must be an amount such as 1344.70 EUR` } : { value: m };
    }
    case "integer": {
      const n = Number(t.replace(/,/g, ""));
      return Number.isInteger(n) ? { value: n } : { error: `${spec.name} must be a whole number` };
    }
    case "boolean": return t === "true" || t === "false" ? { value: t === "true" } : { error: `${spec.name} must be true or false` };
    case "array": case "object":
      try { return { value: JSON.parse(t) }; } catch { return { error: `${spec.name} must be valid JSON` }; }
    default: return { value: t };
  }
}

/** The expected fields of a draft, or the first thing wrong with it. */
function draftFields(draft: ExpectedDraft, fields: FieldSpec[] | null): { fields: Record<string, unknown>; error: string | null } {
  if (draft.mode === "json" || !fields) {
    try {
      const parsed: unknown = JSON.parse(draft.json || "{}");
      return isRec(parsed) ? { fields: parsed, error: null } : { fields: {}, error: "The expected fields must be a JSON object" };
    } catch { return { fields: {}, error: "The expected fields are not valid JSON" }; }
  }
  const out: Record<string, unknown> = { ...draft.extra };
  for (const spec of fields) {
    const r = parseValue(spec, draft.values[spec.name] ?? "");
    if (r.error) return { fields: {}, error: r.error };
    if (r.value !== undefined) out[spec.name] = r.value;
  }
  return { fields: out, error: null };
}

/** Splits an object of expected values into the form values of the schema fields and the rest. */
export function draftFromValues(values: Record<string, unknown>, fields: FieldSpec[] | null): Pick<ExpectedDraft, "values" | "extra" | "json"> {
  const names = new Set((fields ?? []).map((f) => f.name));
  const form: Record<string, string> = {};
  const extra: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(values)) {
    if (names.has(k)) form[k] = isMoney(v) ? moneyInput(v) : typeof v === "object" && v !== null ? JSON.stringify(v) : valueText(v);
    else extra[k] = v;
  }
  return { values: form, extra, json: JSON.stringify(values, null, 2) };
}

export function draftToExample(documentId: string, draft: ExpectedDraft, fields: FieldSpec[] | null): EvalExample {
  return { document_id: documentId, expected_fields: draftFields(draft, fields).fields, expected_labels: draft.labels, notes: draft.notes.trim() };
}

/** A draft is ready when it parses and expects at least one field or label. */
export function draftIssue(draft: ExpectedDraft, fields: FieldSpec[] | null): string | null {
  const r = draftFields(draft, fields);
  if (r.error) return r.error;
  if (Object.keys(r.fields).length === 0 && draft.labels.length === 0) return "Give at least one expected field or label";
  return null;
}

function FieldInput({ spec, value, onChange }: { spec: FieldSpec; value: string; onChange: (v: string) => void }) {
  const hint = spec.type === "date" ? "As in the schema, for example 2026-03-31" : spec.type === "currency" ? "An amount with its currency code, for example 1344.70 EUR" : spec.type === "array" || spec.type === "object" ? "JSON" : undefined;
  let control;
  if (spec.type === "boolean" || (spec.type === "enum" && spec.enum?.length)) {
    const options = spec.type === "boolean" ? ["true", "false"] : (spec.enum as string[]);
    control = <Select aria-label={spec.name} value={value} onChange={onChange} className="w-full" placeholder="Not expected" options={[{ value: "", label: "Not expected" }, ...options.map((o) => ({ value: o, label: o }))]} />;
  } else if (spec.type === "array" || spec.type === "object") {
    control = <TextArea aria-label={spec.name} value={value} onChange={(e) => onChange(e.target.value)} rows={2} placeholder="Not expected" className="font-mono text-[12px]" />;
  } else {
    control = <Input aria-label={spec.name} value={value} onChange={(e) => onChange(e.target.value)} placeholder="Not expected" />;
  }
  return (
    <div className="flex flex-col gap-1">
      <span className="text-[12px] font-medium">{spec.name}<span className="ml-1.5 font-normal text-[var(--faint)]">{spec.type}</span></span>
      {control}
      {hint && <span className="text-[12px] text-[var(--muted)]">{hint}</span>}
    </div>
  );
}

/** Expected labels and field values of one document: chips for the taxonomy's labels, a form generated from the schema, or JSON. */
export function ExpectedEditor({ draft, onChange, fields, labelChoices }: { draft: ExpectedDraft; onChange: (next: ExpectedDraft) => void; fields: FieldSpec[] | null; labelChoices: string[] }) {
  const toggle = (label: string) => onChange({ ...draft, labels: draft.labels.includes(label) ? draft.labels.filter((l) => l !== label) : [...draft.labels, label] });
  const formMode = draft.mode === "form" && !!fields;
  const switchTo = (mode: "form" | "json") => {
    if (mode === "json") { onChange({ ...draft, mode, json: JSON.stringify(draftFields(draft, fields).fields, null, 2) }); return; }
    const parsed = draftFields(draft, null);
    onChange({ ...draft, mode, ...(parsed.error ? {} : draftFromValues(parsed.fields, fields)) });
  };
  const jsonError = !formMode ? draftFields(draft, null).error : null;

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-col gap-1.5">
        <span className="font-medium">Expected labels</span>
        {labelChoices.length > 0 ? (
          <div className="flex flex-wrap gap-1.5" role="group" aria-label="Expected labels">
            {labelChoices.map((l) => <Chip key={l} selected={draft.labels.includes(l)} onClick={() => toggle(l)}>{l}</Chip>)}
          </div>
        ) : (
          <>
            <Input aria-label="Expected labels" value={draft.labels.join(", ")} placeholder="invoice, finance/receipt"
              onChange={(e) => onChange({ ...draft, labels: e.target.value.split(",").map((s) => s.trim()).filter(Boolean) })} />
            <span className="text-[12px] text-[var(--muted)]">Separate labels with commas. Choose a taxonomy for the set to pick from its labels.</span>
          </>
        )}
      </div>
      <div className="flex flex-col gap-2">
        <div className="flex items-center gap-2">
          <span className="flex-1 font-medium">Expected fields</span>
          {fields && (
            <div role="group" aria-label="Edit expected fields as" className="inline-flex gap-1">
              <Chip selected={formMode} onClick={() => switchTo("form")}>Form</Chip>
              <Chip selected={!formMode} onClick={() => switchTo("json")}>JSON</Chip>
            </div>
          )}
        </div>
        {formMode ? (
          <>
            {fields.length === 0 && <span className="text-[12px] text-[var(--muted)]">The schema has no fields.</span>}
            <div className="grid gap-3 md:grid-cols-2">
              {fields.map((f) => <FieldInput key={f.name} spec={f} value={draft.values[f.name] ?? ""} onChange={(v) => onChange({ ...draft, values: { ...draft.values, [f.name]: v } })} />)}
            </div>
            {Object.keys(draft.extra).length > 0 && <span className="text-[12px] text-[var(--muted)]">{Object.keys(draft.extra).length} value(s) for fields outside the schema are kept; edit them in JSON.</span>}
          </>
        ) : (
          <>
            <TextArea aria-label="Expected fields as JSON" value={draft.json} onChange={(e) => onChange({ ...draft, json: e.target.value })} rows={6} invalid={!!jsonError} spellCheck={false}
              className="font-mono text-[12px]" placeholder={'{\n  "invoice_number": "INV-1001",\n  "total": 1250.5\n}'} />
            <span className={jsonError ? "text-[12px] text-[var(--err)]" : "text-[12px] text-[var(--muted)]"}>{jsonError ?? "An object of field name to expected value, in the form the schema normalizes it to."}</span>
          </>
        )}
      </div>
      <label className="flex flex-col gap-1">
        <span className="font-medium">Notes</span>
        <Input value={draft.notes} onChange={(e) => onChange({ ...draft, notes: e.target.value })} placeholder="Why this document is in the set (optional)" maxLength={500} />
      </label>
    </div>
  );
}
