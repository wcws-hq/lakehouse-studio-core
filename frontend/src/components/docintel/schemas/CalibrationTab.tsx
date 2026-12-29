// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { Gauge, ShieldCheck, WandSparkles } from "lucide-react";
import type { VizSpec } from "@/components/charts";
import { Badge, Button, Select, Table, toast, type Column } from "@/components/shell";
import { ChartCard } from "../ChartCard";
import type { ConfigCtx } from "../ConfigEditorFrame";
import { useProjectCtx } from "../ProjectShell";
import { send, useDocAccess, useFetch } from "../api";
import type { CalibrationRun, CalibrationState, ExtractionSchema, ProjectRecord } from "../types";
import { Card, LoadError, Notice, fmtNum } from "../ui";

type Row = { field: string; feedback: number; fitted: boolean; method: string; samples: number | null; error: number | null; threshold: number | null };

const percent = (v: number) => `${Math.round(v * 100)}%`;
const TARGETS = [0.9, 0.95, 0.99].map((v) => ({ value: String(v), label: `${percent(v)} right` }));

/** The lowest raw confidence at which a calibrator says at least `target` of the results are right (linear between its points), or null when it never gets there. */
function reliableFrom(x: number[], y: number[], target: number): number | null {
  const at = y.findIndex((v) => v >= target);
  if (at < 0) return null;
  if (at === 0 || y[at] === y[at - 1]) return x[at];
  return x[at - 1] + ((target - y[at - 1]) * (x[at] - x[at - 1])) / (y[at] - y[at - 1]);
}

/**
 * The confidence calibrators of a schema. Each field's raw confidence is mapped to the share of results that turned out right, learned from the
 * corrections made in review. Fields without enough reviewed feedback keep their raw confidence.
 */
export function CalibrationTab({ ctx }: { ctx: ConfigCtx<ExtractionSchema> }) {
  const access = useDocAccess();
  const { project, reload: reloadProject } = useProjectCtx();
  const id = ctx.record.id;
  const data = useFetch<CalibrationState>(`/api/docintel/schemas/${encodeURIComponent(id)}/calibration`);
  const [busy, setBusy] = useState(false);
  const [applying, setApplying] = useState(false);
  const [chosen, setChosen] = useState<string | null>(null);
  const [target, setTarget] = useState("0.95");

  const required = useMemo(() => new Set(ctx.body.fields.filter((f) => f.required).map((f) => f.name)), [ctx.body.fields]);
  const rows = useMemo<Row[]>(() => {
    const d = data.data;
    if (!d) return [];
    const names = [...new Set([...ctx.body.fields.map((f) => f.name), ...Object.keys(d.feedback_counts), ...Object.keys(d.calibrators)])];
    return names.map((field) => {
      const cal = d.calibrators[field];
      return { field, feedback: d.feedback_counts[field] ?? 0, fitted: !!cal, method: cal ? cal.method : "-", samples: cal ? cal.n : null, error: cal ? cal.ece_after : null,
        threshold: cal ? reliableFrom(cal.x, cal.y, Number(target)) : null };
    });
  }, [data.data, ctx.body.fields, target]);

  const fittedFields = rows.filter((r) => r.fitted).map((r) => r.field);
  const field = chosen && fittedFields.includes(chosen) ? chosen : fittedFields[0] ?? null;

  // review_below flags a result when any required field is under it: the highest per-field threshold keeps every required field at the target.
  const gate = rows.filter((r) => r.fitted && required.has(r.field));
  const unreachable = gate.filter((r) => r.threshold === null).map((r) => r.field);
  const suggested = gate.length > 0 && unreachable.length === 0 ? Math.ceil(Math.max(...gate.map((r) => r.threshold ?? 0)) * 100) / 100 : null;
  const current = project.settings.extract.review_below ?? null;
  const spec = useMemo<VizSpec | null>(() => {
    const cal = field ? data.data?.calibrators[field] : undefined;
    if (!cal) return null;
    return {
      type: "cartesian", xKind: "value", stack: "none", legend: "bottom",
      series: [
        { kind: "line", name: "Observed accuracy", points: cal.x.map((x, i): [number, number] => [x, cal.y[i]]), symbols: "always" },
        { kind: "line", name: "Perfect calibration", points: [[0, 0], [1, 1]], dashed: true, symbols: "never", quiet: true },
      ],
      x: { title: "Raw confidence", min: 0, max: 1, format: percent },
      y: { title: "Share correct", min: 0, max: 1, format: percent },
    };
  }, [field, data.data]);

  async function fit() {
    setBusy(true);
    try {
      const out = await send<CalibrationRun>("POST", `/api/docintel/schemas/${encodeURIComponent(id)}/calibrate`);
      const n = Object.keys(out.fitted).length;
      if (n > 0) toast.success(`Fitted calibrators for ${n} ${n === 1 ? "field" : "fields"}`);
      else toast.info(Object.values(out.skipped)[0] ?? "No field has reviewed corrections yet, so raw confidence is still used.");
      data.reload();
    } catch {
      // `send` already showed the server's message.
    } finally {
      setBusy(false);
    }
  }

  async function apply() {
    if (suggested === null) return;
    setApplying(true);
    try {
      await send<ProjectRecord>("PUT", `/api/docintel/projects/${encodeURIComponent(project.id)}`, { settings: { ...project.settings, extract: { ...project.settings.extract, review_below: suggested } } });
      toast.success(`Results with a required field below ${percent(suggested)} now go to review`, { description: "Saved as the review threshold of the project." });
      reloadProject();
    } catch {
      // `send` already showed the server's message.
    } finally {
      setApplying(false);
    }
  }

  const columns: Column<Row>[] = [
    { key: "field", header: "Field", width: "22%", cell: (r) => <span className="truncate font-mono text-[12px]" title={r.field}>{r.field}</span> },
    { key: "feedback", header: "Reviewed examples", width: "16%", align: "right", cell: (r) => fmtNum(r.feedback) },
    { key: "state", header: "Confidence", width: "18%", cell: (r) => (r.fitted ? <Badge tone="ok" dot>Calibrated</Badge> : <Badge tone="neutral">Raw confidence</Badge>) },
    { key: "method", header: "Method", width: "12%", cell: (r) => r.method },
    { key: "error", header: "Calibration error", width: "14%", align: "right", cell: (r) => (r.error === null ? <span className="text-[var(--faint)]">-</span> : r.error.toFixed(3)) },
    { key: "threshold", header: `Reliable from (${percent(Number(target))})`, align: "right", cell: (r) => (!r.fitted ? <span className="text-[var(--faint)]">-</span> : r.threshold === null ? <span className="text-[var(--muted)]">Never</span> : percent(r.threshold)) },
  ];

  return (
    <div className="flex flex-col gap-4">
      <Notice tone="info">
        Confidence starts as a raw score from the model, the text match and the validators. Each time a person accepts or corrects a result in review, the outcome is kept.
        Fitting turns that history into a calibrator per field, so a reported 90% means about nine in ten were right. A field with too few reviewed examples keeps its raw confidence.
      </Notice>
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="primary" icon={<WandSparkles />} loading={busy} disabled={!access?.manage} onClick={fit}
          title={access && !access.manage ? "Your role cannot change schemas" : undefined}>Fit calibrators from reviewed corrections</Button>
        <span className="text-[12px] text-[var(--muted)]">Fitting uses every reviewed correction of this schema, across its versions.</span>
      </div>
      {data.error ? <LoadError title="Calibration could not be loaded" message={data.error} onRetry={data.reload} />
        : (
          <>
            <Card title="Fields" icon={<Gauge />} hue="violet" flush>
              <Table columns={columns} rows={rows} rowKey={(r) => r.field} loading={!data.data} minWidth={620}
                empty={<p className="px-4 py-6 text-center text-[var(--muted)]">This schema has no fields yet.</p>} />
            </Card>
            <Card title="Review threshold" icon={<ShieldCheck />} hue="violet" hint="Results with a required field below the threshold are sent to review. Choose how reliable a result must be to skip review.">
              <div className="flex flex-col gap-3">
                <div className="flex flex-wrap items-center gap-2">
                  <span>Results I skip review for should be</span>
                  <Select value={target} onChange={setTarget} aria-label="Target accuracy" className="w-36" options={TARGETS} />
                </div>
                {gate.length === 0 ? (
                  <Notice tone="info">The threshold looks at required fields. {required.size === 0 ? "This schema has no required field." : "None of the required fields is calibrated yet."} Mark a field required, review some results and fit the calibrators to get a suggestion.</Notice>
                ) : unreachable.length > 0 ? (
                  <Notice tone="warn">{unreachable.join(", ")} {unreachable.length === 1 ? "never reaches" : "never reach"} {percent(Number(target))} right at any confidence, so no threshold can promise it. Choose a lower target or review more results.</Notice>
                ) : (
                  <div className="flex flex-wrap items-center gap-3">
                    <span className="font-medium" role="status">Suggested review threshold: {suggested === null ? "-" : percent(suggested)}</span>
                    <span className="text-[var(--muted)]">Now: {current === null ? "none" : percent(current)}</span>
                    <Button variant="primary" icon={<ShieldCheck />} loading={applying} disabled={!access?.manage || suggested === null || current === suggested} onClick={() => void apply()}
                      title={access && !access.manage ? "Your role cannot change project settings" : undefined}>{current === suggested ? "Applied" : "Apply to the project"}</Button>
                  </div>
                )}
              </div>
            </Card>
            {data.data && (
              <ChartCard title="Reliability curve" hint="Observed accuracy against raw confidence. The dashed line is a perfectly calibrated field." icon={<Gauge />} hue="violet" spec={spec} height={280}
                empty={fittedFields.length === 0 ? "No field is calibrated yet. Review some results, then fit the calibrators." : "This calibrator did not store a curve to draw."}
                actions={fittedFields.length > 1 ? <Select value={field} onChange={setChosen} aria-label="Field" className="w-44" options={fittedFields.map((f) => ({ value: f, label: f }))} /> : undefined} />
            )}
          </>
        )}
    </div>
  );
}
