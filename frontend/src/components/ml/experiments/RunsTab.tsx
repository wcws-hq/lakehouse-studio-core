// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import { BarChart3, CircleHelp, ListChecks, RefreshCw, Search, Table2 } from "lucide-react";
import { api } from "@/app/lib";
import { Button, EmptyState, IconButton, Input, Select, Skeleton, toast } from "@/components/shell";
import { ButtonGroup, ConfirmDialog, Popover, useFetch, useTrainBlock } from "@/components/ml/ui";
import { ErrorState } from "./parts";
import { ChartsView } from "./charts/ChartsView";
import { BrushBanner } from "./charts/ParallelPlot";
import { useRunBrushes } from "./charts/brush";
import { RunColorContext, useRunColors } from "./charts/colors";
import { EvaluationView } from "./evaluation/EvaluationView";
import { RunColumns } from "./RunColumns";
import { RunsTable } from "./RunsTable";
import { TrainDialog } from "./TrainDialog";
import { TIME_RANGES, allColumns, columnsKey, defaultColumns, looksLikeFilter, widthsKey, type SortState, type TimeRange } from "./columns";
import { useStored } from "./storage";
import { enc, type RunsPage } from "./types";

const PAGE_SIZE = 50;
type Mode = "table" | "chart" | "evaluation";
type State = "active" | "deleted";

const HELP = [
  ["metrics.rmse < 1", "Compare a metric"],
  ["params.model = 'tree'", "Match a parameter"],
  ["tags.team = 'ml' and metrics.r2 > 0.8", "Combine with and"],
  ["attributes.status = 'FINISHED'", "Run attributes"],
  ["params.model LIKE 'gb%'", "LIKE and ILIKE patterns"],
];

/** Everything inside the Runs tab: filter toolbar, table / chart / evaluation views, selection actions and paging. */
export function RunsTab({ experimentId, experimentName, deleted, onChanged }: { experimentId: string; experimentName: string; deleted: boolean; onChanged: () => void }) {
  const router = useRouter();
  const [text, setText] = useState("");
  const [applied, setApplied] = useState({ search: "", filter: "" });
  const [state, setState] = useState<State>("active");
  const [range, setRange] = useState<TimeRange>("all");
  const [cutoff, setCutoff] = useState<number | null>(null);
  const [mode, setMode] = useStored<Mode>(`ml.experiment.${experimentId}.runsMode`);
  const view: Mode = mode ?? "table";
  const [sort, setSort] = useState<SortState>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [chosen, setColumns] = useStored<string[]>(columnsKey(experimentId));
  const [train, setTrain] = useState(false);
  const trainBlock = useTrainBlock(); // training starts a process on the server: refused (403) without code.execute, and to a read-only role
  const [confirm, setConfirm] = useState<"delete" | "restore" | null>(null);
  const { brushes, set: setBrush, clear: clearBrushes, brushedRunIds } = useRunBrushes();
  const [more, setMore] = useState<{ pages: RunsPage[]; token: string | null; loading: boolean }>({ pages: [], token: null, loading: false });

  // The box takes MLflow filter syntax (metrics.rmse < 1) or, when the text is no filter, a run-name search.
  useEffect(() => {
    const t = setTimeout(() => {
      const v = text.trim();
      setApplied(looksLikeFilter(v) ? { search: "", filter: v } : { search: v, filter: "" });
    }, 400);
    return () => clearTimeout(t);
  }, [text]);

  const params = new URLSearchParams({ view: state, limit: String(PAGE_SIZE), order_by: sort ? `${sort.key} ${sort.dir}` : "attributes.start_time DESC" });
  if (applied.search) params.set("search", applied.search);
  if (applied.filter) params.set("filter", applied.filter);
  if (cutoff !== null) params.set("started_after", String(cutoff));
  const query = params.toString();
  const first = useFetch<RunsPage>(`/api/experiments/${enc(experimentId)}/runs?${query}`, more.pages.length > 0 ? 0 : 10000);

  // Reset pagination and selection whenever the query or experiment changes.
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { setMore({ pages: [], token: null, loading: false }); setSelected(new Set()); }, [query, experimentId]);

  useEffect(() => { clearBrushes(); }, [experimentId, clearBrushes]);

  const pages = useMemo(() => (first.data ? [first.data, ...more.pages] : []), [first.data, more.pages]);
  const runs = useMemo(() => pages.flatMap((p) => p.items), [pages]);
  const nextToken = more.pages.length ? more.token : first.data?.next_page_token ?? null;
  const keys = useMemo(() => {
    const union = (f: (p: RunsPage) => string[]) => [...new Set(pages.flatMap(f))].sort();
    return { param: union((p) => p.param_keys), metric: union((p) => p.metric_keys), tag: union((p) => p.tag_keys) };
  }, [pages]);

  const defs = useMemo(() => allColumns(keys), [keys]);
  const defsById = useMemo(() => new Map(defs.map((d) => [d.id, d])), [defs]);
  const columns = chosen ?? defaultColumns(keys);
  const visible = defs.filter((d) => columns.includes(d.id)).map((d) => d.id);
  const selectedRuns = runs.filter((r) => selected.has(r.run_id));
  const brushedRuns = useMemo(() => (brushedRunIds ? runs.filter((r) => brushedRunIds.has(r.run_id)) : runs), [runs, brushedRunIds]);
  const colors = useRunColors(runs);

  async function loadMore() {
    if (!nextToken) return;
    setMore((m) => ({ ...m, loading: true }));
    try {
      const page = await api<RunsPage>(`/api/experiments/${enc(experimentId)}/runs?${query}&page_token=${enc(nextToken)}`);
      setMore((m) => ({ pages: [...m.pages, page], token: page.next_page_token, loading: false }));
    } catch (e) { toast.error(e); setMore((m) => ({ ...m, loading: false })); }
  }

  async function bulk(action: "delete" | "restore") {
    const count = selected.size;
    await api(`/api/experiments/runs/${action}`, { method: "POST", body: JSON.stringify({ run_ids: [...selected] }) });
    toast.success(`${action === "delete" ? "Deleted" : "Restored"} ${count} run${count === 1 ? "" : "s"}`);
    setConfirm(null); setSelected(new Set()); first.reload(); onChanged();
  }

  const filtering = applied.search !== "" || applied.filter !== "" || range !== "all";
  const MODES = [
    { value: "table" as Mode, label: <span className="inline-flex items-center gap-1.5"><Table2 size={14} />Table</span> },
    { value: "chart" as Mode, label: <span className="inline-flex items-center gap-1.5"><BarChart3 size={14} />Chart</span> },
    { value: "evaluation" as Mode, label: <span className="inline-flex items-center gap-1.5"><ListChecks size={14} />Evaluation</span> },
  ];

  return (
    <RunColorContext.Provider value={colors}>
    <div>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <Input leading={<Search />} aria-label="Search runs" placeholder="Search runs by name or filter, e.g. metrics.rmse < 1" value={text} onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter") { const v = text.trim(); setApplied(looksLikeFilter(v) ? { search: "", filter: v } : { search: v, filter: "" }); } }}
          wrapperClassName="w-[440px] max-w-full" className={applied.filter ? "mono" : undefined} />
        <Popover icon={<CircleHelp size={16} />} align="left" width={360}>
          {() => (
            <div className="px-3 py-1">
              <div className="mb-1 font-semibold">Filter syntax</div>
              <div className="mb-2 text-[12px] text-[var(--muted)]">Press Enter to apply. Text that is not a filter searches run names.</div>
              {HELP.map(([code, what]) => (
                <button key={code} type="button" className="block w-full rounded px-2 py-1 text-left hover:bg-[var(--hover)]" onClick={() => setText(code)}>
                  <code className="mono text-[12px]">{code}</code><div className="text-[12px] text-[var(--muted)]">{what}</div>
                </button>
              ))}
            </div>
          )}
        </Popover>
        <Select<TimeRange> aria-label="Time created" value={range} className="min-w-[150px]" options={TIME_RANGES.map((t) => ({ value: t.value, label: t.value === "all" ? "Time created: all" : t.label }))}
          onChange={(v) => { setRange(v); const ms = TIME_RANGES.find((t) => t.value === v)?.ms ?? 0; setCutoff(ms ? Date.now() - ms : null); }} />
        <Select<State> aria-label="State" value={state} className="min-w-[130px]" options={[{ value: "active", label: "State: Active" }, { value: "deleted", label: "State: Deleted" }]} onChange={setState} />
        {view === "table" && <RunColumns defs={defs} visible={visible} onChange={setColumns} onReset={() => setColumns(null)} />}
        {sort && <Button variant="ghost" onClick={() => setSort(null)}>Clear sort</Button>}

        <div className="ml-auto flex items-center gap-2">
          {selected.size > 0 && (
            <>
              <span className="text-[var(--muted)]">{selected.size} selected</span>
              <Button disabled={selected.size < 2} title={selected.size < 2 ? "Select two or more runs" : undefined}
                onClick={() => router.push(`/experiments/compare?ids=${[...selected].map(enc).join(",")}&exp=${enc(experimentId)}`)}>Compare</Button>
              {state === "deleted" ? <Button onClick={() => setConfirm("restore")}>Restore</Button> : <Button variant="danger" onClick={() => setConfirm("delete")}>Delete</Button>}
              <Button variant="ghost" onClick={() => setSelected(new Set())}>Clear</Button>
            </>
          )}
          <IconButton label="Refresh" icon={<RefreshCw />} onClick={() => { first.reload(); onChanged(); }} />
          <ButtonGroup<Mode> value={view} onChange={setMode} options={MODES} />
        </div>
      </div>

      {first.error && !first.data && <ErrorState title="Could not load runs" message={first.error} onRetry={first.reload} />}
      {first.error && first.data && <div className="mb-3"><ErrorState compact title="Runs could not be refreshed" message={first.error} onRetry={first.reload} /></div>}

      {!first.data && !first.error && (
        <div role="status" aria-label="Loading runs" className="overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--panel)]">
          {Array.from({ length: 7 }, (_, i) => (
            <div key={i} className="flex h-[var(--row-h)] items-center gap-4 border-b border-[var(--divider)] px-3 last:border-b-0">
              <Skeleton className="size-4" /><Skeleton className="h-3" style={{ width: `${[26, 20, 30, 24][i % 4]}%` }} /><Skeleton className="ml-auto h-3 w-24" /><Skeleton className="h-3 w-16" />
            </div>
          ))}
        </div>
      )}
      {first.data && runs.length === 0 && (
        <EmptyState art={state === "deleted" ? "folder" : filtering ? "search" : "chart"}
          title={state === "deleted" ? "No deleted runs" : filtering ? "No runs match the current search or filter" : "This experiment has no runs yet"}
          description={state === "active" && !filtering && !deleted ? "Runs appear here when code logs to this experiment with MLflow, or when you train a sample model." : undefined}
          action={state === "active" && !filtering && !deleted ? <Button variant="primary" disabled={trainBlock !== undefined} title={trainBlock} onClick={() => setTrain(true)}>Train sample model</Button> : undefined} />
      )}
      {runs.length > 0 && brushedRunIds !== null && view === "table" && <div className="mb-3"><BrushBanner count={brushedRuns.length} total={runs.length} onClear={clearBrushes} /></div>}
      {runs.length > 0 && view === "table" && (
        <RunsTable runs={brushedRuns} columns={visible} defs={defsById} selected={selected} onSelect={setSelected} sort={sort} onSort={setSort}
          experimentId={experimentId} widthsKey={widthsKey(experimentId)} maxHeight="calc(100vh - 300px)" />
      )}
      {runs.length > 0 && view === "chart" && <ChartsView experimentId={experimentId} runs={runs} keys={keys} brushes={brushes} brushedRunIds={brushedRunIds} onBrush={setBrush} onClearBrushes={clearBrushes} />}
      {runs.length > 0 && view === "evaluation" && <EvaluationView experimentId={experimentId} runs={selectedRuns.length >= 1 ? selectedRuns : runs} scoped={selectedRuns.length >= 1} />}
      {runs.length > 0 && (
        <div className="flex items-center justify-between py-3 text-[var(--muted)]">
          <span className="tnum">{runs.length} run{runs.length === 1 ? "" : "s"} loaded{nextToken ? ", more available" : ""}</span>
          {nextToken && <Button onClick={loadMore} loading={more.loading}>Load more</Button>}
        </div>
      )}

      {train && <TrainDialog defaultExperiment={experimentName} onClose={() => setTrain(false)} onFinished={() => { first.reload(); onChanged(); }} />}
      {confirm && (
        <ConfirmDialog title={confirm === "delete" ? "Delete runs?" : "Restore runs?"} confirmLabel={confirm === "delete" ? "Delete" : "Restore"}
          message={`${confirm === "delete" ? "Moves" : "Restores"} ${selected.size} selected run${selected.size === 1 ? "" : "s"} ${confirm === "delete" ? "to the deleted state" : "to the active state"}.`}
          onCancel={() => setConfirm(null)} onConfirm={() => bulk(confirm)} />
      )}
    </div>
    </RunColorContext.Provider>
  );
}
