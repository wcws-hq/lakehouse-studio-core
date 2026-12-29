// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { Activity, BarChart3 } from "lucide-react";
import type { VizSpec } from "@/components/charts";
import { Badge, Select, type BadgeTone } from "@/components/shell";
import { ChartCard } from "../ChartCard";
import { useFetch } from "../api";
import { Card, LoadError, Notice, PaneSkeleton, Stat, StatRow, fmtNum, fmtPct } from "../ui";
import type { DriftReport, DriftStatus } from "./model";

const WINDOWS = [{ value: "7", label: "Last 7 days" }, { value: "30", label: "Last 30 days" }, { value: "90", label: "Last 90 days" }];

const STATUS: Record<DriftStatus, { label: string; tone: BadgeTone; summary: string }> = {
  ok: { label: "Stable", tone: "ok", summary: "Recent documents look like the documents the model learned from." },
  watch: { label: "Watch", tone: "warn", summary: "Recent documents are starting to differ from the training data." },
  drifted: { label: "Drifted", tone: "err", summary: "Recent documents differ clearly from the training data." },
  insufficient_data: { label: "Not enough data", tone: "neutral", summary: "There are too few recent predictions to judge." },
};

function distributionSpec(report: DriftReport): VizSpec | null {
  const rows = report.distribution ?? [];
  if (rows.length === 0) return null;
  return {
    type: "cartesian", stack: "none", legend: "bottom", categories: rows.map((r) => r.label),
    series: [
      { name: "Training data", kind: "bar", values: rows.map((r) => r.reference), format: (v) => fmtPct(v, 1) },
      { name: "Recent predictions", kind: "bar", values: rows.map((r) => r.recent), format: (v) => fmtPct(v, 1) },
    ],
    y: { title: "Share of documents", min: 0, format: (v) => fmtPct(v) },
  };
}

/** Drift of the documents seen in a recent window against the data the active model was trained on. */
export function DriftPanel({ taxonomyId }: { taxonomyId: string }) {
  const [days, setDays] = useState("30");
  const drift = useFetch<DriftReport>(`/api/docintel/taxonomies/${encodeURIComponent(taxonomyId)}/drift?days=${days}`);
  const report = drift.data;
  const spec = useMemo(() => (report ? distributionSpec(report) : null), [report]);

  if (drift.error) return <LoadError title="Drift could not be loaded" message={drift.error} onRetry={drift.reload} />;
  if (!report) return <PaneSkeleton rows={6} />;
  const look = STATUS[report.status] ?? STATUS.insufficient_data;
  const th = report.thresholds;

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-3">
        <Select value={days} onChange={setDays} options={WINDOWS} aria-label="Time window" className="w-[170px]" />
        <Badge tone={look.tone} dot>{look.label}</Badge>
        <span className="text-[var(--muted)]">{look.summary}</span>
      </div>
      {(report.status === "watch" || report.status === "drifted") && (
        <Notice tone={report.status === "drifted" ? "err" : "warn"}>
          <div className="font-medium">{report.status === "drifted" ? "The documents have drifted" : "Documents are starting to drift"}</div>
          {report.recommendation && <p>{report.recommendation}</p>}
        </Notice>
      )}
      {report.status === "insufficient_data" && (
        <Notice tone="info">
          Drift needs at least {th?.min_predictions ?? 30} predictions with the active model in the window; {fmtNum(report.n_recent)} {report.n_recent === 1 ? "was" : "were"} made. {report.recommendation}
        </Notice>
      )}
      <StatRow>
        <Stat label="Predictions in window" icon={<Activity />} hue="blue" value={fmtNum(report.n_recent)} sub={report.model_version ? `model v${report.model_version}` : undefined} />
        <Stat label="Label shift (PSI)" icon={<BarChart3 />} hue="violet" value={report.psi === null ? "-" : report.psi.toFixed(3)} tone={report.psi !== null && th && report.psi >= th.psi_drifted ? "err" : report.psi !== null && th && report.psi >= th.psi_watch ? "warn" : undefined}
          sub={th ? `Watch at ${th.psi_watch}, drifted at ${th.psi_drifted}${typeof report.psi_raw === "number" ? `. Before noise correction: ${report.psi_raw.toFixed(3)}` : ""}` : "Population stability index"} />
        <Stat label="Confidence change" icon={<Activity />} hue="amber" value={report.confidence_shift === null ? "-" : `${report.confidence_shift > 0 ? "+" : ""}${(report.confidence_shift * 100).toFixed(1)} pts`}
          tone={report.confidence_shift !== null && th && report.confidence_shift <= -th.confidence_drop_drifted ? "err" : report.confidence_shift !== null && th && report.confidence_shift <= -th.confidence_drop_watch ? "warn" : undefined} sub="Average top confidence vs training" />
        <Stat label="Low confidence share" icon={<Activity />} hue="cyan" value={fmtPct(report.low_confidence_share, 1)} sub={report.reference?.low_confidence_share !== undefined ? `Training: ${fmtPct(report.reference.low_confidence_share, 1)}` : undefined} />
        <Stat label="Vocabulary coverage" icon={<Activity />} hue="emerald" value={fmtPct(report.vocabulary_coverage, 0)} sub="Words seen in training" />
      </StatRow>
      {report.recent_accuracy && (
        <p className="text-[var(--muted)]">Accuracy of recent predictions that a reviewer checked: <strong className="text-[var(--text)]">{fmtPct(report.recent_accuracy.accuracy, 1)}</strong> over {report.recent_accuracy.n} reviewed {report.recent_accuracy.n === 1 ? "document" : "documents"}.</p>
      )}
      <ChartCard title="Label mix" icon={<BarChart3 />} hue="blue" spec={spec} height={280}
        hint="Share of documents per label in the training data and in the recent window. Big gaps mean the kind of documents is changing."
        empty="No label distribution is available for this window." />
      <Card title="How to read this" hint="Drift compares recent predictions with the examples the active model learned from.">
        <ul className="list-disc space-y-1 pl-5 text-[13px] text-[var(--muted)]">
          <li><strong className="text-[var(--text)]">Label shift</strong> measures how much the mix of labels moved. Below {th?.psi_watch ?? 0.1} is stable; above {th?.psi_drifted ?? 0.25} is a clear change.</li>
          <li><strong className="text-[var(--text)]">Confidence change</strong> falls when the model meets documents unlike its training data, often before accuracy shows it.</li>
          <li><strong className="text-[var(--text)]">Vocabulary coverage</strong> is the share of recent words the model has seen; a drop points to new document types or languages.</li>
          <li>When drift is flagged, review a sample of recent documents, correct what is wrong, and train again.</li>
        </ul>
      </Card>
    </div>
  );
}
