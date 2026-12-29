// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { useFetch } from "../api";
import type { ClassifierModel } from "../types";

/**
 * Shapes the classifier routes answer with (backend/app/docintel/classify, service.classifier_overview) and defensive readers of the
 * metrics of a trained model: the readers return empty values for anything missing so an older or partial record still renders.
 */

export type PerLabelMetrics = { label: string; precision: number | null; recall: number | null; f1: number | null; support: number | null };
export type Confusion = { labels: string[]; matrix: number[][] };
export type CalibrationBin = { lo: number; hi: number; n: number; confidence: number; accuracy: number };

export type DriftStatus = "ok" | "watch" | "drifted" | "insufficient_data";
export type DriftReport = {
  taxonomy_id?: string; window_days?: number; status: DriftStatus; psi: number | null; psi_raw?: number | null; js_distance: number | null; confidence_shift: number | null; low_confidence_share: number | null;
  n_recent: number; vocabulary_coverage?: number | null; recent_accuracy?: { accuracy: number; n: number } | null; model_version?: number | null;
  distribution?: { label: string; reference: number; recent: number; delta: number }[];
  reference?: { n_examples?: number; mean_top_confidence?: number; low_confidence_share?: number; vocabulary_coverage?: number } | null;
  thresholds?: { psi_watch: number; psi_drifted: number; confidence_drop_watch: number; confidence_drop_drifted: number; min_predictions: number };
  recommendation?: string;
};

export type ClassifierOverview = {
  taxonomy: { id: string; name: string };
  models: ClassifierModel[];
  active: ClassifierModel | null;
  training_examples: number;
  label_counts: Record<string, number>;
  drift: DriftReport | null;
};

export type TrainingExample = { id: string; document_id: string | null; labels: string[]; text: string; source: string; created_by: string; created_at: string };

/** The classifier status of a taxonomy: trained versions, the active one, how many reviewed examples exist. */
export function useClassifier(taxonomyId: string) {
  return useFetch<ClassifierOverview>(`/api/docintel/taxonomies/${encodeURIComponent(taxonomyId)}/classifier`);
}

const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);
const rec = (v: unknown): Record<string, unknown> | null => (v !== null && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null);

export function readPerLabel(metrics: ClassifierModel["metrics"] | undefined): PerLabelMetrics[] {
  const per = rec(metrics?.per_label);
  if (!per) return [];
  return Object.entries(per).map(([label, v]) => {
    const m = rec(v);
    return { label, precision: num(m?.precision), recall: num(m?.recall), f1: num(m?.f1), support: num(m?.support) };
  });
}

export function readConfusion(metrics: ClassifierModel["metrics"] | undefined): Confusion | null {
  const c = rec(metrics?.confusion);
  if (!c || !Array.isArray(c.labels) || !Array.isArray(c.matrix)) return null;
  const labels = c.labels.map(String);
  const matrix = c.matrix.map((row) => (Array.isArray(row) ? row.map((x) => num(x) ?? 0) : []));
  if (labels.length === 0 || matrix.length !== labels.length || matrix.some((r) => r.length !== labels.length)) return null;
  return { labels, matrix };
}

export function readCalibration(metrics: ClassifierModel["metrics"] | undefined): CalibrationBin[] {
  const bins = rec(metrics?.calibration)?.bins;
  if (!Array.isArray(bins)) return [];
  return bins.flatMap((b) => {
    const r = rec(b);
    const lo = num(r?.lo), hi = num(r?.hi), n = num(r?.n), confidence = num(r?.confidence), accuracy = num(r?.accuracy);
    return lo === null || hi === null || n === null || confidence === null || accuracy === null ? [] : [{ lo, hi, n, confidence, accuracy }];
  });
}
