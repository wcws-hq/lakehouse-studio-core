// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { GitCompare, X } from "lucide-react";
import { api } from "@/app/lib";
import { EmptyState, IconButton, Page, PageHeader, Skeleton, Tabs } from "@/components/shell";
import { linkCls, useFetch } from "@/components/ml/ui";
import { BrushBanner } from "./charts/ParallelPlot";
import { useRunBrushes } from "./charts/brush";
import { useRunColors } from "./charts/colors";
import { DetailsTable } from "./compare/DetailsTable";
import { FinalMetric } from "./compare/FinalMetric";
import { ParallelCoordinates } from "./compare/ParallelCoordinates";
import { ScatterPlot } from "./compare/ScatterPlot";
import { axisCatalog, defaultAxes, defaultScatter, isNumericAxis, metricAxis, paramAxis, uniqueLabels, type AxisId } from "./compare/axes";
import { ErrorState, RunDot } from "./parts";
import { MetricGrid, type MetricChart } from "./run/MetricGrid";
import { SYSTEM_PREFIX, type RunExtras } from "./run/types";
import { enc, type CompareData, type Experiment, type RunRow } from "./types";

type Tab = "viz" | "details" | "charts";
const TABS: { value: Tab; label: string }[] = [{ value: "viz", label: "Visualizations" }, { value: "details", label: "Run details" }, { value: "charts", label: "Metric charts" }];
const NO_RUNS: RunRow[] = [];

function useRunExtras(ids: string[]) {
  const [extras, setExtras] = useState<Record<string, RunExtras | undefined>>({});
  const key = ids.join(",");
  useEffect(() => {
    let alive = true;
    for (const id of key.split(",").filter(Boolean)) {
      api<RunExtras>(`/api/run-detail/${enc(id)}`).then((e) => { if (alive) setExtras((m) => ({ ...m, [id]: e })); }).catch(() => undefined);
    }
    return () => { alive = false; };
  }, [key]);
  return extras;
}

export function ComparePage() {
  const search = useSearchParams();
  const router = useRouter();
  const ids = search.get("ids") ?? "";
  const idList = ids.split(",").filter(Boolean);
  // The API refuses fewer than two runs, so the page does not ask.
  const enough = idList.length >= 2;
  const data = useFetch<CompareData>(enough ? `/api/experiments/runs/compare?ids=${idList.map(enc).join(",")}` : null);
  const runs = data.data?.runs;
  const exp = search.get("exp") ?? runs?.[0]?.experiment_id ?? null;
  const experiment = useFetch<Experiment>(exp ? `/api/experiments/${enc(exp)}` : null);
  const extras = useRunExtras(runs ? idList : []);
  const [tab, setTab] = useState<Tab>("viz");

  const colorMap = useRunColors(runs ?? NO_RUNS);
  const colors = useMemo(() => Object.fromEntries(colorMap), [colorMap]);
  const { brushes, set: setBrush, clear: clearBrush, brushedRunIds } = useRunBrushes();
  const shown = useMemo(() => (runs && brushedRunIds ? runs.filter((r) => brushedRunIds.has(r.run_id)) : runs ?? NO_RUNS), [runs, brushedRunIds]);
  const labels = useMemo(() => uniqueLabels(runs ?? NO_RUNS), [runs]);
  const catalog = useMemo(() => axisCatalog(runs ?? NO_RUNS), [runs]);
  const numeric = useMemo(() => [...catalog.params.map(paramAxis), ...catalog.metrics.map(metricAxis)].filter((a) => isNumericAxis(runs ?? NO_RUNS, a)), [catalog, runs]);
  const [axes, setAxes] = useState<AxisId[] | null>(null);
  const [sx, setSx] = useState<AxisId | null>(null);
  const [sy, setSy] = useState<AxisId | null>(null);
  const [finalMetric, setFinalMetric] = useState("");

  const parallel = axes ?? defaultAxes(runs ?? NO_RUNS, numeric);
  const pair = useMemo(() => defaultScatter(runs ?? NO_RUNS, numeric), [runs, numeric]);
  const scatterX = sx && numeric.includes(sx) ? sx : pair?.[0];
  const scatterY = sy && numeric.includes(sy) && sy !== scatterX ? sy : sx && numeric.includes(sx) ? numeric.find((a) => a !== sx) : pair?.[1];
  const metricKeys = Object.keys(data.data?.metric_history ?? {}).sort();
  const finalKey = metricKeys.includes(finalMetric) ? finalMetric : metricKeys[0];

  const charts = useMemo<MetricChart[]>(() => {
    if (!data.data) return [];
    const history = data.data.metric_history;
    return Object.keys(history).sort((a, b) => Number(a.startsWith(SYSTEM_PREFIX)) - Number(b.startsWith(SYSTEM_PREFIX)) || a.localeCompare(b)).map((k) => ({
      key: k, title: k,
      series: shown.filter((r) => history[k][r.run_id]).map((r) => ({ label: labels[r.run_id], color: colors[r.run_id], points: history[k][r.run_id] })),
    })).filter((c) => c.series.length > 0);
  }, [shown, data.data, colors, labels]);

  const remove = (id: string) => {
    const next = idList.filter((i) => i !== id);
    router.replace(`/experiments/compare?ids=${next.join(",")}${search.get("exp") ? `&exp=${enc(search.get("exp")!)}` : ""}`);
  };

  const openRun = (runId: string) => {
    const run = runs?.find((r) => r.run_id === runId);
    if (run) router.push(`/experiments/${run.experiment_id}/runs/${run.run_id}`);
  };

  return (
    <Page>
      <PageHeader
        breadcrumb={[{ label: "Experiments", href: "/experiments" }, ...(exp ? [{ label: experiment.data?.name ?? exp, href: `/experiments/${enc(exp)}` }] : []), { label: "Compare" }]}
        icon={<GitCompare />} iconHue="cyan"
        title={runs ? `Comparing ${runs.length} runs` : "Comparing runs"}
        description={experiment.data ? <>From experiment <b className="font-semibold text-[var(--text)]">{experiment.data.name}</b></> : undefined} />
      {runs && (
        <ul className="mb-4 flex flex-wrap gap-2" aria-label="Runs in this comparison">
          {shown.map((r) => (
            <li key={r.run_id} className="inline-flex max-w-full items-center gap-2 rounded-full border border-[var(--line)] bg-[var(--panel)] py-1 pl-3 pr-1.5">
              <RunDot color={colors[r.run_id]} />
              <Link href={`/experiments/${r.experiment_id}/runs/${r.run_id}`} className={`${linkCls} min-w-0 truncate`}>{labels[r.run_id]}</Link>
              {runs.length > 2
                ? <IconButton size="sm" label={`Remove ${labels[r.run_id]} from comparison`} icon={<X />} onClick={() => remove(r.run_id)} className="rounded-full" />
                : <span className="w-1.5" />}
            </li>
          ))}
        </ul>
      )}
      {!enough && (
        <EmptyState art="chart" title={idList.length === 0 ? "No runs to compare" : "Select at least two runs"}
          description="Select two or more runs on an experiment page and choose Compare." />
      )}
      {data.error && <ErrorState title="Could not compare these runs" message={data.error} onRetry={data.reload} />}
      {enough && !data.data && !data.error && (
        <div role="status" aria-label="Loading runs" className="space-y-4"><Skeleton className="h-8 w-80" /><Skeleton className="h-[380px] w-full" /></div>
      )}
      {runs && data.data && (
        <>
          <Tabs tabs={TABS} value={tab} onChange={setTab} className="mb-4" />
          {brushedRunIds !== null && <div className="mb-3"><BrushBanner count={shown.length} total={runs.length} onClear={clearBrush} /></div>}
          {tab === "viz" && (
            <div className="space-y-5">
              <ParallelCoordinates runs={runs} colors={colors} labels={labels} catalog={catalog} axes={parallel} onAxes={setAxes}
                brush={brushes.parallel ?? null} onBrush={(b) => setBrush("parallel", b)} onOpenRun={openRun} />
              {numeric.length >= 2 && scatterX && scatterY
                ? <ScatterPlot runs={shown} colors={colors} labels={labels} numeric={numeric} xAxis={scatterX} yAxis={scatterY} onX={setSx} onY={setSy} onOpenRun={openRun} />
                : <EmptyState art="chart" compact title="Not enough numeric values" description="The scatter plot needs at least two numeric parameters or metrics logged by these runs." />}
              {finalKey && <FinalMetric runs={shown} colors={colors} labels={labels} metricKeys={metricKeys} metric={finalKey} onMetric={setFinalMetric} />}
            </div>
          )}
          {tab === "details" && <DetailsTable runs={shown} colors={colors} extras={extras} onRemove={remove} />}
          {tab === "charts" && (charts.length === 0
            ? <EmptyState art="chart" title="No metrics to chart" description="None of these runs logged metrics." />
            : <MetricGrid charts={charts} />)}
        </>
      )}
    </Page>
  );
}
