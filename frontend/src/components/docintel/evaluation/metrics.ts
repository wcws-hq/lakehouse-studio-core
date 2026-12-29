// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { EvalRunRecord } from "../types";
import { fmtCost, fmtMs, fmtNum, fmtPct } from "../ui";

/**
 * Readers for the JSON of an evaluation run: `metrics` (schema `docintel.eval-metrics/v1`), `examples` and the answer of `GET /eval/compare`
 * (backend/app/docintel/evaluation.py, eval_metrics.py). Every number may be null when it is undefined for the run (no labels, no schema, no citations),
 * so each reader answers null or an empty list and the page shows what exists.
 */

type Rec = Record<string, unknown>;

export const isRec = (v: unknown): v is Rec => typeof v === "object" && v !== null && !Array.isArray(v);
const toNum = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);
const rec = (v: unknown): Rec | null => (isRec(v) ? v : null);
const str = (v: unknown): string => (typeof v === "string" ? v : "");

type Prf = { precision: number | null; recall: number | null; f1: number | null; accuracy: number | null; support: number | null };
export type FieldMetric = Prf & { name: string; coverage: number | null; meanConfidence: number | null; citationPrecision: number | null };
export type LabelMetric = { name: string; precision: number | null; recall: number | null; f1: number | null; support: number | null; predicted: number | null };
export type CalibrationBin = { lo: number; hi: number; confidence: number | null; accuracy: number | null; count: number };
export type Confusion = { labels: string[]; matrix: number[][] };
export type Latency = { mean: number | null; p50: number | null; p95: number | null; p99: number | null; max: number | null };

export type RunMetrics = {
  examples: number | null;
  evaluated: number | null;
  errored: number | null;
  micro: Prf | null;
  macro: Prf | null;
  exactAccuracy: number | null;
  perField: FieldMetric[];
  labelAccuracy: number | null;
  labelMacroF1: number | null;
  labelMicroF1: number | null;
  perLabel: LabelMetric[];
  confusion: Confusion | null;
  ece: number | null;
  eceFields: number | null;
  eceLabels: number | null;
  brier: number | null;
  calibration: CalibrationBin[];
  citationPrecision: number | null;
  coverage: number | null;
  latency: Latency | null;
  latencySamples: number[];
  costUsd: number | null;
  tokensIn: number | null;
  tokensOut: number | null;
  modelCalls: number | null;
  warnings: string[];
};

function readPrf(r: Rec | null): Prf | null {
  if (!r) return null;
  return { precision: toNum(r.precision), recall: toNum(r.recall), f1: toNum(r.f1), accuracy: toNum(r.accuracy), support: toNum(r.support ?? r.n) };
}

function readPerField(fields: Rec | null): FieldMetric[] {
  const per = rec(fields?.per_field);
  if (!per) return [];
  return Object.entries(per).flatMap(([name, v]) => {
    const r = rec(v);
    const prf = readPrf(r);
    return r && prf ? [{ ...prf, name, coverage: toNum(r.coverage), meanConfidence: toNum(r.mean_confidence), citationPrecision: toNum(r.citation_precision) }] : [];
  });
}

function readPerLabel(labels: Rec | null): LabelMetric[] {
  const per = rec(labels?.per_label);
  if (!per) return [];
  return Object.entries(per).flatMap(([name, v]) => {
    const r = rec(v);
    return r ? [{ name, precision: toNum(r.precision), recall: toNum(r.recall), f1: toNum(r.f1), support: toNum(r.support), predicted: toNum(r.predicted) }] : [];
  });
}

function readConfusion(labels: Rec | null): Confusion | null {
  const c = rec(labels?.confusion);
  if (!c || !Array.isArray(c.labels) || !Array.isArray(c.matrix)) return null;
  const names = c.labels.map(String);
  const matrix = c.matrix.map((row) => (Array.isArray(row) ? row.map((v) => toNum(v) ?? 0) : []));
  return names.length > 0 && matrix.length === names.length ? { labels: names, matrix } : null;
}

function readCalibration(cal: Rec | null): CalibrationBin[] {
  const bins = cal && Array.isArray(cal.bins) ? (cal.bins as unknown[]) : [];
  return bins.flatMap((b, i) => {
    const r = rec(b);
    return r ? [{ lo: toNum(r.lo) ?? i / bins.length, hi: toNum(r.hi) ?? (i + 1) / bins.length, confidence: toNum(r.mean_confidence), accuracy: toNum(r.accuracy), count: toNum(r.n) ?? 0 }] : [];
  });
}

/** Per example latency in milliseconds (the metrics carry only percentiles; the distribution comes from the examples). */
function exampleLatencies(examples: Rec[]): number[] {
  return examples.map((e) => toNum(e.latency_ms)).filter((v): v is number => v !== null);
}

export function readMetrics(run: Pick<EvalRunRecord, "metrics" | "examples">): RunMetrics {
  const m = run.metrics ?? {};
  const fields = rec(m.fields);
  const labels = rec(m.labels);
  const cal = rec(m.calibration);
  const lat = rec(m.latency_ms);
  const latency: Latency | null = lat ? { mean: toNum(lat.mean), p50: toNum(lat.p50), p95: toNum(lat.p95), p99: toNum(lat.p99), max: toNum(lat.max) } : null;
  const micro = readPrf(rec(fields?.micro));
  return {
    examples: toNum(m.n_examples) ?? (run.examples?.length || null),
    evaluated: toNum(m.n_evaluated),
    errored: toNum(m.n_errored),
    micro,
    macro: readPrf(rec(fields?.macro)),
    exactAccuracy: toNum(rec(fields?.micro)?.exact_accuracy),
    perField: readPerField(fields),
    labelAccuracy: toNum(labels?.accuracy),
    labelMacroF1: toNum(labels?.macro_f1),
    labelMicroF1: toNum(labels?.micro_f1),
    perLabel: readPerLabel(labels),
    confusion: readConfusion(labels),
    ece: toNum(cal?.ece),
    eceFields: toNum(rec(cal?.fields)?.ece),
    eceLabels: toNum(rec(cal?.labels)?.ece),
    brier: toNum(cal?.brier),
    calibration: readCalibration(cal),
    citationPrecision: toNum(m.citation_precision),
    coverage: toNum(rec(m.coverage)?.overall),
    latency,
    latencySamples: exampleLatencies(run.examples ?? []),
    costUsd: toNum(m.cost_usd),
    tokensIn: toNum(m.tokens_in),
    tokensOut: toNum(m.tokens_out),
    modelCalls: toNum(m.model_calls),
    warnings: Array.isArray(m.warnings) ? m.warnings.map(String) : [],
  };
}

// ---------------------------------------------------------------- per example results

type ExampleOutcome = "pass" | "fail";
type FieldOutcome = { name: string; expected: unknown; predicted: unknown; correct: boolean | null; confidence: number | null; detail: string };

export type ExampleRow = {
  documentId: string;
  filename: string;
  outcome: ExampleOutcome;
  error: string | null;
  wrong: string[];
  fields: FieldOutcome[];
  labelExpected: string[];
  labelPredicted: string[];
  labelCorrect: boolean | null;
  latencyMs: number | null;
  costUsd: number | null;
};

const strings = (v: unknown): string[] => (Array.isArray(v) ? v.map(String) : []);

export function readExamples(run: Pick<EvalRunRecord, "examples">): ExampleRow[] {
  return (run.examples ?? []).map((raw) => {
    const label = rec(raw.label);
    const fieldMap = rec(raw.fields) ?? {};
    const fields: FieldOutcome[] = Object.entries(fieldMap).flatMap(([name, v]) => {
      const f = rec(v);
      return f ? [{ name, expected: f.expected, predicted: f.predicted, correct: typeof f.correct === "boolean" ? f.correct : null, confidence: toNum(f.confidence), detail: str(f.detail) }] : [];
    });
    const error = rec(raw.error);
    const outcome: ExampleOutcome = typeof raw.passed === "boolean" ? (raw.passed ? "pass" : "fail") : error ? "fail" : "pass";
    return {
      documentId: str(raw.document_id),
      filename: str(raw.filename),
      outcome,
      error: error ? str(error.message) || str(error.code) || "The example failed" : null,
      wrong: fields.filter((f) => f.correct === false).map((f) => f.name),
      fields,
      labelExpected: strings(label?.expected),
      labelPredicted: strings(label?.predicted),
      labelCorrect: typeof label?.correct === "boolean" ? label.correct : null,
      latencyMs: toNum(raw.latency_ms),
      costUsd: toNum(raw.cost_usd),
    };
  });
}

// ---------------------------------------------------------------- compare

export type Change = "improved" | "regressed" | "unchanged" | "n/a";
export type MetricDelta = { name: string; a: number | null; b: number | null; delta: number | null; change: Change | null };
export type ChangedExample = {
  documentId: string;
  filename: string;
  change: "improved" | "regressed" | "mixed";
  fields: { name: string; expected: unknown; a: unknown; b: unknown }[];
  label: { expected: unknown; a: unknown; b: unknown } | null;
};
export type Comparison = {
  metrics: MetricDelta[];
  perField: MetricDelta[];
  changed: ChangedExample[];
  counts: { compared: number | null; changed: number | null; regressed: number | null; improved: number | null };
  onlyA: string[];
  onlyB: string[];
};

function readDeltas(raw: unknown): MetricDelta[] {
  const r = rec(raw);
  if (!r) return [];
  return Object.entries(r).flatMap(([name, v]) => {
    const d = rec(v);
    if (!d) return [];
    const change = d.change === "improved" || d.change === "regressed" || d.change === "unchanged" || d.change === "n/a" ? d.change : null;
    return [{ name, a: toNum(d.a), b: toNum(d.b), delta: toNum(d.delta), change }];
  });
}

function readChanged(raw: unknown): ChangedExample[] {
  if (!Array.isArray(raw)) return [];
  return raw.flatMap((v) => {
    const e = rec(v);
    if (!e || !str(e.document_id)) return [];
    const label = rec(e.label);
    const change = e.change === "improved" || e.change === "regressed" ? e.change : "mixed";
    return [{
      documentId: str(e.document_id),
      filename: str(e.filename),
      change,
      fields: Object.entries(rec(e.fields) ?? {}).flatMap(([name, f]) => { const x = rec(f); return x ? [{ name, expected: x.expected, a: x.a_value, b: x.b_value }] : []; }),
      label: label ? { expected: label.expected, a: label.a_value, b: label.b_value } : null,
    }];
  });
}

export function readComparison(payload: unknown): Comparison {
  const p = rec(payload);
  const ex = rec(p?.examples);
  const counts = rec(ex?.counts);
  return {
    metrics: readDeltas(p?.metrics),
    perField: readDeltas(p?.fields),
    changed: readChanged(ex?.changed),
    counts: { compared: toNum(counts?.compared), changed: toNum(counts?.changed), regressed: toNum(counts?.regressed), improved: toNum(counts?.improved) },
    onlyA: strings(ex?.only_a),
    onlyB: strings(ex?.only_b),
  };
}

/** Metrics where a smaller number is the better one. */
export function lowerIsBetter(name: string): boolean {
  return /(ece|brier|latency|_ms|cost|token|error|fail)/i.test(name);
}

/** "field_f1_micro" as "Field F1 micro". */
export function metricLabel(name: string): string {
  const text = name.replace(/[_.]+/g, " ").replace(/\s+(ms|usd)$/i, "").replace(/\bf1\b/gi, "F1").replace(/\bece\b/gi, "ECE").replace(/\bp(50|95|99)\b/gi, "p$1").trim();
  return text.charAt(0).toUpperCase() + text.slice(1);
}

const isMillis = (name: string) => /(latency|_ms|\bms\b)/i.test(name);
const isCost = (name: string) => /cost/i.test(name);
const isCount = (name: string) => /(token|count|^n_|examples|errored|support)/i.test(name);

/** A metric value in the unit its name implies: milliseconds, dollars, a count, or a share shown as a percentage. */
export function fmtMetric(name: string, v: number | null): string {
  if (v === null) return "-";
  if (isMillis(name)) return fmtMs(v);
  if (isCost(name)) return fmtCost(v);
  if (isCount(name)) return fmtNum(v);
  return v >= 0 && v <= 1 ? fmtPct(v, 1) : v.toFixed(2);
}

/** A change of a metric with its sign: percentage points for shares, the metric's own unit otherwise. */
export function fmtDelta(name: string, d: number | null): string {
  if (d === null) return "-";
  const sign = d > 0 ? "+" : d < 0 ? "-" : "";
  const abs = Math.abs(d);
  if (isMillis(name)) return `${sign}${fmtMs(abs)}`;
  if (isCost(name)) return `${sign}${fmtCost(abs)}`;
  if (isCount(name)) return `${sign}${fmtNum(abs)}`;
  return abs <= 1 ? `${sign}${(abs * 100).toFixed(1)} pt` : `${sign}${abs.toFixed(2)}`;
}
