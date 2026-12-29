// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo } from "react";
import { BarChart3, Clock, Grid3x3, Target } from "lucide-react";
import type { VizSpec } from "@/components/charts";
import { ChartCard } from "../ChartCard";
import { fmtMs, fmtPct } from "../ui";
import type { CalibrationBin, Confusion, FieldMetric } from "./metrics";

const percent = (v: number) => fmtPct(v, v < 0.1 || v > 0.9 ? 1 : 0);

/** F1 of every field, worst first, so the fields to fix are at the top. */
export function FieldF1Chart({ fields }: { fields: FieldMetric[] }) {
  const scored = useMemo(() => fields.filter((f) => f.f1 !== null).sort((a, b) => (b.f1 ?? 0) - (a.f1 ?? 0)), [fields]);
  const spec = useMemo<VizSpec | null>(() => (scored.length === 0 ? null : {
    type: "cartesian", categories: scored.map((f) => f.name), stack: "none", horizontal: true, legend: "hidden", labels: true,
    series: [{ name: "F1", kind: "bar", values: scored.map((f) => f.f1), format: (v) => fmtPct(v, 1) }],
    y: { min: 0, max: 1, format: percent, title: "F1" },
    extras: scored.map((f) => [{ label: "Support", value: String(f.support ?? "-") }, { label: "Precision", value: fmtPct(f.precision, 1) }, { label: "Recall", value: fmtPct(f.recall, 1) }]),
  }), [scored]);
  return <ChartCard title="F1 per field" hint="Worst fields first. Hover for support, precision and recall." icon={<BarChart3 />} hue="blue" spec={spec} height={Math.max(220, scored.length * 30 + 70)}
    empty="This run has no per-field scores. It needs an extraction schema and examples with expected fields." />;
}

/** Expected labels down, predicted labels across. Each row shows the share of that expected label that went to each prediction; the tooltip has the counts. */
export function ConfusionChart({ confusion }: { confusion: Confusion | null }) {
  const spec = useMemo<VizSpec | null>(() => {
    if (!confusion || confusion.labels.length === 0) return null;
    const { labels, matrix } = confusion;
    const kept = matrix.map((row, i) => ({ i, total: row.reduce((s, v) => s + v, 0), row })).filter((r) => r.total > 0); // a label nobody expected has no row, only a column
    if (kept.length === 0) return null;
    const cells = kept.flatMap(({ row, total }, y) => row.map((count, x) => ({ x, y, value: count / total, extras: [{ label: "Count", value: String(count) }, { label: "Expected in total", value: String(total) }] })));
    return { type: "heatmap", xs: labels, ys: kept.map((r) => labels[r.i]), cells, min: 0, max: 1, scale: "blues", legend: true, labels: labels.length <= 10, format: (v) => fmtPct(v, 0), valueTitle: "Share of expected", x: { title: "Predicted" }, y: { title: "Expected" } };
  }, [confusion]);
  return <ChartCard title="Label confusion matrix" hint="Rows add up to 100 percent. The diagonal is correct." icon={<Grid3x3 />} hue="violet" spec={spec}
    height={confusion ? Math.min(560, Math.max(280, confusion.labels.length * 38 + 130)) : 240}
    empty="No label results. Labels need a taxonomy and examples with expected labels." />;
}

/** Reliability diagram: when the model says 80 percent, is it right 80 percent of the time? Points on the dashed diagonal are perfectly calibrated. */
export function CalibrationChart({ bins, ece }: { bins: CalibrationBin[]; ece: number | null }) {
  const spec = useMemo<VizSpec | null>(() => {
    const points = bins.filter((b) => b.count > 0 && b.confidence !== null && b.accuracy !== null).map((b): [number, number | null] => [b.confidence as number, b.accuracy]);
    if (points.length === 0) return null;
    return {
      type: "cartesian", xKind: "value", stack: "none", legend: "bottom",
      series: [
        { name: "Observed accuracy", kind: "line", points, symbols: "always", format: (v) => fmtPct(v, 1) },
        { name: "Perfect calibration", kind: "line", points: [[0, 0], [1, 1]], dashed: true, symbols: "never", format: (v) => fmtPct(v, 0) },
      ],
      x: { title: "Mean confidence of the bin", min: 0, max: 1, format: percent },
      y: { title: "Accuracy", min: 0, max: 1, format: percent },
    };
  }, [bins]);
  return <ChartCard title="Calibration" hint={ece === null ? "Confidence against accuracy." : `Expected calibration error ${fmtPct(ece, 1)}. Lower is better.`} icon={<Target />} hue="emerald" spec={spec} height={300}
    empty="No confidence scores were recorded for this run." />;
}

const HISTOGRAM_BINS = 12;

/** Counts of documents per latency range, between the fastest and the slowest. */
function histogram(samples: number[]): { categories: string[]; counts: number[] } {
  const min = Math.min(...samples);
  const max = Math.max(...samples);
  if (min === max) return { categories: [fmtMs(min)], counts: [samples.length] };
  const width = (max - min) / HISTOGRAM_BINS;
  const counts = Array.from({ length: HISTOGRAM_BINS }, () => 0);
  for (const s of samples) counts[Math.min(HISTOGRAM_BINS - 1, Math.floor((s - min) / width))]++;
  return { categories: counts.map((_, i) => `${fmtMs(min + i * width)} to ${fmtMs(min + (i + 1) * width)}`), counts };
}

/** How long documents took, as a histogram of the per-document latencies. */
export function LatencyChart({ samples, p50, p95 }: { samples: number[]; p50: number | null; p95: number | null }) {
  const spec = useMemo<VizSpec | null>(() => {
    if (samples.length === 0) return null;
    const h = histogram(samples);
    return { type: "cartesian", categories: h.categories, stack: "none", legend: "hidden", series: [{ name: "Documents", kind: "bar", values: h.counts }], x: { title: "Time per document", hideLabels: h.categories.length > 6 }, y: { title: "Documents", integer: true } };
  }, [samples]);
  return <ChartCard title="Latency distribution" hint={p50 === null && p95 === null ? "Time per document." : `Median ${fmtMs(p50)}, p95 ${fmtMs(p95)}.`} icon={<Clock />} hue="amber" spec={spec} height={300}
    empty="No per-document latencies were recorded." />;
}
