// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { CONFIDENCE_MEDIUM, isMoney, moneyInput, moneyText, parseMoney } from "../ui";
import type { ClassificationResult, FieldResult, LabelSpec, ReviewItem, RunRecord } from "../types";

/** One field of the proposal as the reviewer sees it. */
export type FieldRow = {
  name: string; type: string; value: unknown; confidence: number | null; status: "found" | "missing" | "ambiguous"; errors: string[];
  candidates: { value: unknown; confidence?: number }[];
};

/** A stored proposal value is either the bare value or `{value, confidence}`. */
type Boxed = { value: unknown; confidence?: unknown };

/** Fields of the extraction of the run; without a run (it was purged) the values the item stored when it was created. */
export function fieldRows(item: ReviewItem, run: RunRecord | null): FieldRow[] {
  const fields: Record<string, FieldResult> | undefined = run?.extraction?.fields;
  if (fields && Object.keys(fields).length > 0) {
    const values = run?.extraction?.values ?? {};
    return Object.values(fields).map((f) => ({
      name: f.name, type: f.type, value: f.name in values ? values[f.name] : f.normalized_value ?? f.value, confidence: f.confidence, status: f.status,
      errors: f.validation_errors ?? [], candidates: (f.candidates ?? []).filter((c) => c.value !== undefined).map((c) => ({ value: c.value, confidence: c.confidence })),
    }));
  }
  return Object.entries(item.proposed.fields ?? {}).map(([name, raw]) => {
    const boxed = typeof raw === "object" && raw !== null && !Array.isArray(raw) && "value" in raw;
    const value = boxed ? (raw as Boxed).value : raw;
    const confidence = boxed && typeof (raw as Boxed).confidence === "number" ? ((raw as Boxed).confidence as number) : null;
    const type = typeof value === "number" ? "number" : typeof value === "boolean" ? "boolean" : typeof value === "object" && value !== null ? "object" : "string";
    return { name, type, value, confidence, status: value == null ? "missing" : "found", errors: [], candidates: [] };
  });
}

/** A field that deserves the reviewer's eyes first: not found, ambiguous, failing validation or not confident. */
export const needsAttention = (f: FieldRow): boolean => f.status !== "found" || f.errors.length > 0 || (f.confidence != null && f.confidence < CONFIDENCE_MEDIUM);

/** Values of the fields as the proposal has them (what an edit is compared against). */
export function proposedValues(rows: FieldRow[]): Record<string, unknown> {
  return Object.fromEntries(rows.map((r) => [r.name, r.value]));
}

/** A value as text for the screen: strings as written, scalars as text, structures as compact JSON; empty for a missing value. */
export function showValue(v: unknown): string {
  if (v === null || v === undefined) return "";
  if (isMoney(v)) return moneyText(v);
  return typeof v === "string" ? v : typeof v === "object" ? JSON.stringify(v) : String(v);
}

/** Text of a structured value for the editor: indented JSON. Other values as `showValue`. */
export function editText(v: unknown): string {
  if (isMoney(v)) return moneyInput(v);
  return v !== null && typeof v === "object" ? JSON.stringify(v, null, 2) : showValue(v);
}

/** Turns what the reviewer typed into a value of the field's type. Empty text clears the value (null). */
export function parseInput(type: string, text: string): { ok: true; value: unknown } | { ok: false; error: string } {
  const t = text.trim();
  if (t === "") return { ok: true, value: null };
  if (type === "currency") {
    const m = parseMoney(t);
    return m === null ? { ok: false, error: "Enter an amount, with its currency if it differs from the default: 1250.50 EUR." } : { ok: true, value: m };
  }
  if (type === "number" || type === "integer") {
    const n = Number(t.replace(/[\s,]/g, ""));
    if (!Number.isFinite(n)) return { ok: false, error: "Enter a number." };
    if (type === "integer" && !Number.isInteger(n)) return { ok: false, error: "Enter a whole number." };
    return { ok: true, value: n };
  }
  if (type === "boolean") return t === "true" || t === "false" ? { ok: true, value: t === "true" } : { ok: false, error: "Choose yes or no." };
  if (type === "array" || type === "object") {
    try {
      const v: unknown = JSON.parse(t);
      if (type === "array" ? !Array.isArray(v) : typeof v !== "object" || v === null || Array.isArray(v)) return { ok: false, error: type === "array" ? "Enter a JSON list." : "Enter a JSON object." };
      return { ok: true, value: v };
    } catch {
      return { ok: false, error: "This is not valid JSON." };
    }
  }
  return { ok: true, value: text };
}

// ---------------------------------------------------------------- labels

/** Full paths ("finance/invoice") of the leaf labels of a taxonomy, in the order it lists them. */
export function leafPaths(labels: LabelSpec[], parent = ""): string[] {
  return labels.flatMap((l) => {
    const path = parent ? `${parent}/${l.name}` : l.name;
    return l.children.length > 0 ? leafPaths(l.children, path) : [path];
  });
}

/** Label paths the run proposed; without a run the labels stored on the item (strings or `{label}` objects). */
export function proposedLabels(item: ReviewItem, run: RunRecord | null): { label: string; confidence: number | null }[] {
  const c: ClassificationResult | null | undefined = run?.classification;
  if (c && c.labels.length > 0) return c.labels.map((l) => ({ label: l.label, confidence: l.confidence }));
  return (item.proposed.labels ?? []).flatMap((l) => {
    if (typeof l === "string") return [{ label: l, confidence: null }];
    if (typeof l === "object" && l !== null && "label" in l && typeof l.label === "string") {
      const conf = "confidence" in l && typeof l.confidence === "number" ? l.confidence : null;
      return [{ label: l.label, confidence: conf }];
    }
    return [];
  });
}
