// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { Plus, X } from "lucide-react";
import { Badge, Button, IconButton, Input, Select } from "@/components/shell";
import { useFetch } from "../api";
import { fmtMs, isMoney, moneyText } from "../ui";
import type { ConfigRecord, ConfigRef, ConfigVersion, EvalRunRecord, EvalThresholds, ExtractionSchema, FieldSpec, LabelSpec, Taxonomy } from "../types";

// ---------------------------------------------------------------- thresholds

type ThresholdKey = Exclude<keyof EvalThresholds, "per_field_min_f1">;
type ThresholdSpec = { metric: ThresholdKey; label: string; short: string; hint: string; unit: "ratio" | "ms" };

/** The gate checks of an evaluation set, in the order they are shown. `ratio` values are 0..1 in the API and percentages in the forms. */
const THRESHOLDS: ThresholdSpec[] = [
  { metric: "min_field_f1", label: "Field F1 (micro), at least", short: "F1", hint: "Micro F1 over every field of every example.", unit: "ratio" },
  { metric: "min_field_accuracy", label: "Field accuracy, at least", short: "Field accuracy", hint: "Share of expected field values that were extracted correctly.", unit: "ratio" },
  { metric: "min_label_accuracy", label: "Label accuracy, at least", short: "Label accuracy", hint: "Share of examples whose labels match the expected labels.", unit: "ratio" },
  { metric: "min_citation_precision", label: "Citation precision, at least", short: "Citations", hint: "Share of citations that point at text containing the value.", unit: "ratio" },
  { metric: "max_ece", label: "Calibration error (ECE), at most", short: "ECE", hint: "Expected calibration error: how far confidence is from accuracy.", unit: "ratio" },
  { label: "p95 latency in ms, at most", short: "p95", hint: "95th percentile of the time per document.", unit: "ms", metric: "max_p95_latency_ms" },
];

export const EMPTY_THRESHOLDS: EvalThresholds = {
  min_field_f1: null, min_field_accuracy: null, min_label_accuracy: null, max_ece: null, min_citation_precision: null, max_p95_latency_ms: null, per_field_min_f1: {},
};

/** Short phrases of the gate of a set ("F1 >= 85%", "p95 <= 2.0 s", "2 field checks"). Empty when nothing is checked. */
export function thresholdSummary(t: EvalThresholds): string[] {
  const out: string[] = [];
  for (const spec of THRESHOLDS) {
    const v = t[spec.metric];
    if (v == null) continue;
    const cmp = spec.metric.startsWith("max_") ? "<=" : ">=";
    out.push(`${spec.short} ${cmp} ${spec.unit === "ms" ? fmtMs(v) : `${Math.round(v * 1000) / 10}%`}`);
  }
  const perField = Object.keys(t.per_field_min_f1 ?? {}).length;
  if (perField) out.push(`${perField} field check${perField === 1 ? "" : "s"}`);
  return out;
}

/** Pass or fail of a run against its gate; neutral while there is no gate result (a run that has not finished, or no thresholds). */
export function GateChip({ gate, status }: { gate: EvalRunRecord["gate"] | undefined; status?: EvalRunRecord["status"] }) {
  if (gate) return <Badge tone={gate.passed ? "ok" : "err"} dot>{gate.passed ? "Gate passed" : "Gate failed"}</Badge>;
  return <Badge tone="neutral">{status && status !== "succeeded" ? "No gate yet" : "No gate"}</Badge>;
}

const toPercent = (v: number | null): number | null => (v === null ? null : Math.round(v * 1000) / 10);

/** A number input that keeps what the person is typing ("8." stays "8.") and reports a number, or null when empty. */
export function NumField({ label, hint, suffix, value, onChange, disabled, min, max, step, placeholder = "Not checked" }: {
  label: string; hint?: string; suffix?: string; value: number | null; onChange: (v: number | null) => void; disabled?: boolean; min?: number; max?: number; step?: number; placeholder?: string;
}) {
  const [text, setText] = useState(value === null ? "" : String(value));
  const [seen, setSeen] = useState(value);
  // A value changed from outside (a reset) replaces the text unless the text already means that value.
  if (seen !== value) {
    setSeen(value);
    setText((t) => ((t.trim() === "" ? null : Number(t)) === value ? t : value === null ? "" : String(value)));
  }
  const invalid = text.trim() !== "" && (Number.isNaN(Number(text)) || (min !== undefined && Number(text) < min) || (max !== undefined && Number(text) > max));
  return (
    <label className="flex flex-col gap-1">
      <span className="font-medium">{label}</span>
      <Input type="number" inputMode="decimal" value={text} min={min} max={max} step={step} disabled={disabled} invalid={invalid} placeholder={placeholder}
        trailing={suffix} onChange={(e) => { setText(e.target.value); onChange(e.target.value.trim() === "" || Number.isNaN(Number(e.target.value)) ? null : Number(e.target.value)); }} />
      {hint && <span className="text-[12px] text-[var(--muted)]">{hint}</span>}
    </label>
  );
}

/** True when every filled value is inside its range, so the form can be saved. */
export function thresholdsValid(t: EvalThresholds): boolean {
  const ratio = (v: number | null) => v === null || (v >= 0 && v <= 1);
  return ratio(t.min_field_f1) && ratio(t.min_field_accuracy) && ratio(t.min_label_accuracy) && ratio(t.min_citation_precision) && ratio(t.max_ece)
    && (t.max_p95_latency_ms === null || t.max_p95_latency_ms >= 1) && Object.values(t.per_field_min_f1).every((v) => v >= 0 && v <= 1);
}

/** The gate form: one input per check, plus a minimum F1 for chosen fields. `fieldNames` (from the set's schema) turns the field input into a list. */
export function ThresholdsEditor({ value, onChange, fieldNames, disabled }: { value: EvalThresholds; onChange: (next: EvalThresholds) => void; fieldNames?: string[]; disabled?: boolean }) {
  const [draftField, setDraftField] = useState("");
  const perField = Object.entries(value.per_field_min_f1 ?? {});
  const free = (fieldNames ?? []).filter((n) => !(n in (value.per_field_min_f1 ?? {})));
  const addField = (name: string) => {
    const clean = name.trim();
    if (!clean || clean in value.per_field_min_f1) return;
    onChange({ ...value, per_field_min_f1: { ...value.per_field_min_f1, [clean]: 0.8 } });
    setDraftField("");
  };
  return (
    <div className="flex flex-col gap-5">
      <div className="grid gap-4 md:grid-cols-2">
        {THRESHOLDS.map((spec) => (
          spec.unit === "ratio" ? (
            <NumField key={spec.metric} label={spec.label} hint={spec.hint} suffix="%" min={0} max={100} step={1} disabled={disabled}
              value={toPercent(value[spec.metric])} onChange={(v) => onChange({ ...value, [spec.metric]: v === null ? null : v / 100 })} />
          ) : (
            <NumField key={spec.metric} label={spec.label} hint={spec.hint} suffix="ms" min={1} step={100} disabled={disabled}
              value={value[spec.metric]} onChange={(v) => onChange({ ...value, [spec.metric]: v === null ? null : Math.round(v) })} />
          )
        ))}
      </div>
      <div className="flex flex-col gap-2">
        <div>
          <div className="font-medium">Minimum F1 per field</div>
          <div className="text-[12px] text-[var(--muted)]">A run fails the gate when any listed field scores below its minimum, even if the overall F1 passes.</div>
        </div>
        {perField.length === 0 && <div className="text-[12px] text-[var(--faint)]">No field checks.</div>}
        {perField.map(([name, min]) => (
          <div key={name} className="flex items-end gap-2">
            <div className="min-w-0 flex-1 truncate pb-1.5 font-mono text-[12px]" title={name}>{name}</div>
            <div className="w-[140px]">
              <NumField label={`F1 of ${name}`} suffix="%" min={0} max={100} step={1} disabled={disabled} value={toPercent(min)}
                onChange={(v) => onChange({ ...value, per_field_min_f1: { ...value.per_field_min_f1, [name]: (v ?? 0) / 100 } })} />
            </div>
            <IconButton label={`Remove the check of ${name}`} icon={<X />} disabled={disabled}
              onClick={() => onChange({ ...value, per_field_min_f1: Object.fromEntries(perField.filter(([n]) => n !== name)) })} />
          </div>
        ))}
        {!disabled && (fieldNames && fieldNames.length > 0 ? (
          free.length > 0 && <Select value={null} onChange={addField} aria-label="Add a field check" placeholder="Add a field check" className="w-[260px]" options={free.map((n) => ({ value: n, label: n }))} />
        ) : (
          <form className="flex items-center gap-2" onSubmit={(e) => { e.preventDefault(); addField(draftField); }}>
            <Input aria-label="Field name" value={draftField} onChange={(e) => setDraftField(e.target.value)} placeholder="Field name" wrapperClassName="w-[220px]" />
            <Button type="submit" icon={<Plus />} disabled={!draftField.trim()}>Add check</Button>
          </form>
        ))}
      </div>
    </div>
  );
}

/** The fields of the extraction schema a reference points at (null while loading or without a schema). */
export function useSchemaFields(ref: ConfigRef | null | undefined): { fields: FieldSpec[] | null; error: string | null } {
  const record = useFetch<ConfigRecord>(ref && !ref.version ? `/api/docintel/schemas/${encodeURIComponent(ref.id)}` : null);
  const version = ref ? ref.version ?? record.data?.latest?.version ?? null : null;
  const stored = useFetch<ConfigVersion>(ref && version ? `/api/docintel/schemas/${encodeURIComponent(ref.id)}/versions/${encodeURIComponent(version)}` : null);
  const body = ref && stored.data ? (stored.data.body as ExtractionSchema | null) : null;
  return { fields: body?.fields ?? null, error: ref ? record.error ?? stored.error : null };
}

/** Every label of the taxonomy a reference points at as a full path ("finance/invoice"), parents included. */
export function useTaxonomyLabels(ref: ConfigRef | null | undefined): string[] {
  const record = useFetch<ConfigRecord>(ref && !ref.version ? `/api/docintel/taxonomies/${encodeURIComponent(ref.id)}` : null);
  const version = ref ? ref.version ?? record.data?.latest?.version ?? null : null;
  const stored = useFetch<ConfigVersion>(ref && version ? `/api/docintel/taxonomies/${encodeURIComponent(ref.id)}/versions/${encodeURIComponent(version)}` : null);
  return useMemo(() => {
    const body = ref && stored.data ? (stored.data.body as Taxonomy | null) : null;
    const out: string[] = [];
    const walk = (labels: LabelSpec[], prefix: string) => {
      for (const l of labels) {
        const path = prefix ? `${prefix}/${l.name}` : l.name;
        out.push(path);
        walk(l.children ?? [], path);
      }
    };
    walk(body?.labels ?? [], "");
    return out;
  }, [ref, stored.data]);
}

/** A concise rendering of an expected or extracted value (cells and lists). */
export function valueText(v: unknown): string {
  if (v === null || v === undefined) return "";
  if (typeof v === "string") return v;
  if (isMoney(v)) return moneyText(v);
  return JSON.stringify(v);
}
