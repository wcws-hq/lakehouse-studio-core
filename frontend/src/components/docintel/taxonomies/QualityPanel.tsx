// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { Grid3x3, LineChart, Table2 } from "lucide-react";
import type { VizSpec } from "@/components/charts";
import { Badge, Button, EmptyState, Select, Table, type Column, type SortState } from "@/components/shell";
import { ChartCard } from "../ChartCard";
import type { ClassifierModel } from "../types";
import { Card, Notice, fmtPct, whenShort } from "../ui";
import { readCalibration, readConfusion, readPerLabel, type PerLabelMetrics } from "./model";

const MAX_LABELLED_CELLS = 12;

function confusionSpec(model: ClassifierModel): VizSpec | null {
  const c = readConfusion(model.metrics);
  if (!c) return null;
  const n = c.labels.length;
  const cells = c.matrix.flatMap((row, y) => {
    const total = row.reduce((s, v) => s + v, 0);
    return row.map((count, x) => ({ x, y, value: total > 0 ? count / total : 0, extras: [{ label: "Documents", value: `${count} of ${total}` }] }));
  });
  return {
    type: "heatmap", xs: c.labels, ys: c.labels, cells, min: 0, max: 1, scale: "blues", legend: true, labels: n <= MAX_LABELLED_CELLS,
    format: (v) => fmtPct(v), valueTitle: "Share of the true label", x: { title: "Predicted label" }, y: { title: "True label" },
  };
}

function calibrationSpec(model: ClassifierModel): VizSpec | null {
  const bins = readCalibration(model.metrics);
  if (bins.length === 0) return null;
  return {
    type: "cartesian", xKind: "value", stack: "none", legend: "bottom",
    series: [
      { name: "Model", kind: "line", points: bins.map((b) => [b.confidence, b.accuracy] as [number, number]), symbols: "always", format: (v) => fmtPct(v, 1) },
      { name: "Perfectly calibrated", kind: "line", points: [[0, 0], [1, 1]], dashed: true, symbols: "never", quiet: true },
    ],
    x: { title: "Confidence", min: 0, max: 1, format: (v) => fmtPct(v) }, y: { title: "Accuracy", min: 0, max: 1, format: (v) => fmtPct(v) },
  };
}

/** Per-label precision, recall and F1 of the selected model, its confusion matrix and its calibration, as measured by cross-validation. */
export function QualityPanel({ models, model, onPick, labelCounts, onTrain }: {
  models: ClassifierModel[];
  model: ClassifierModel | null;
  onPick: (id: string) => void;
  labelCounts: Record<string, number>;
  onTrain: () => void;
}) {
  const [sort, setSort] = useState<SortState>({ key: "f1", dir: "asc" });
  const perLabel = useMemo(() => (model ? readPerLabel(model.metrics) : []), [model]);
  const sorted = useMemo(() => {
    const dir = sort.dir === "asc" ? 1 : -1;
    const value = (r: PerLabelMetrics): number | string => (sort.key === "label" ? r.label : sort.key === "precision" ? r.precision ?? -1 : sort.key === "recall" ? r.recall ?? -1 : sort.key === "support" ? r.support ?? -1 : r.f1 ?? -1);
    return [...perLabel].sort((a, b) => {
      const x = value(a), y = value(b);
      return (typeof x === "string" ? x.localeCompare(String(y)) : x - (y as number)) * dir;
    });
  }, [perLabel, sort]);
  const confusion = useMemo(() => (model ? confusionSpec(model) : null), [model]);
  const calibration = useMemo(() => (model ? calibrationSpec(model) : null), [model]);

  if (!model) {
    return (
      <Card>
        <EmptyState compact art="data" title="No trained model to inspect" description="Quality metrics appear after the first training run. They come from cross-validation on your reviewed examples."
          action={<Button variant="primary" onClick={onTrain}>Go to training</Button>} />
      </Card>
    );
  }

  const columns: Column<PerLabelMetrics>[] = [
    { key: "label", header: "Label", sortable: true, cell: (r) => <span className="font-mono text-[12px]" title={r.label}>{r.label}</span> },
    { key: "precision", header: "Precision", width: "100px", align: "right", sortable: true, cell: (r) => fmtPct(r.precision, 1) },
    { key: "recall", header: "Recall", width: "100px", align: "right", sortable: true, cell: (r) => fmtPct(r.recall, 1) },
    { key: "f1", header: "F1", width: "100px", align: "right", sortable: true, cell: (r) => <span className="font-medium">{fmtPct(r.f1, 1)}</span> },
    { key: "support", header: "Tested on", width: "100px", align: "right", sortable: true, cell: (r) => r.support ?? "-" },
    { key: "examples", header: "Examples", width: "90px", align: "right", cell: (r) => labelCounts[r.label] ?? 0 },
  ];

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-3">
        <Select value={model.id} onChange={onPick} aria-label="Model version" className="min-w-[220px]"
          options={models.map((m) => ({ value: m.id, label: `Version ${m.version}${m.active ? " (active)" : ""}`, description: `${m.n_examples} examples, ${whenShort(m.created_at)}` }))} />
        {model.active ? <Badge tone="ok" dot>Active</Badge> : <Badge>Not active</Badge>}
        <span className="text-[12px] text-[var(--muted)]">
          {model.algorithm}, {model.n_examples} examples, {model.metrics.cv_folds ?? "?"} folds{typeof model.metrics.cv_method === "string" ? ` (${model.metrics.cv_method.replace(/_/g, " ")})` : ""}.
          Every number is measured on examples the model did not train on.
        </span>
      </div>
      {typeof model.metrics.cv_accuracy === "number" && model.metrics.cv_accuracy < 0.6 && (
        <Notice tone="warn">Accuracy is low. Add more reviewed examples for the labels with a low F1 below, or sharpen their descriptions, then train again.</Notice>
      )}
      <Card title="Per label" icon={<Table2 />} hue="cyan" hint="Precision: of the documents given this label, how many were right. Recall: of the documents that have this label, how many were found." flush>
        <Table columns={columns} rows={sorted} rowKey={(r) => r.label} sort={sort} onSort={setSort} minWidth={640}
          empty={<EmptyState compact art="list" title="No per-label metrics" description="This model version did not record them." />} />
      </Card>
      <div className="grid gap-4 xl:grid-cols-2">
        <ChartCard title="Confusion matrix" icon={<Grid3x3 />} hue="blue" spec={confusion} height={Math.min(560, 150 + model.labels.length * 30)}
          hint="Rows are the true labels, columns the predicted ones; each row adds up to 100%. A bright diagonal is good. Hover a cell for document counts."
          empty="This model version did not record a confusion matrix." />
        <ChartCard title="Calibration" icon={<LineChart />} hue="violet" spec={calibration} height={Math.min(560, 150 + model.labels.length * 30)}
          hint="Documents grouped by the model's confidence against how often it was right. Points on the dashed line mean a 70% confident answer is right 70% of the time."
          empty="This model version did not record calibration bins." />
      </div>
    </div>
  );
}
