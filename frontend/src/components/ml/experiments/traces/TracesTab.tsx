// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { RefreshCw } from "lucide-react";
import { api } from "@/app/lib";
import { Button, EmptyState, IconButton, SearchInput, Select, Skeleton, toast } from "@/components/shell";
import { CodeBlock, ConfirmDialog, fmtNum, linkCls, useFetch } from "@/components/ml/ui";
import { formatDate, timeAgo } from "@/components/workspace/ui";
import { ErrorState, TraceState } from "../parts";
import { ResizeHandle, useColumnWidths } from "../resize";
import { EncryptedLabel } from "@/components/ai-governance/LockedContent";
import { enc, trackingSetup, trackingUri, type TraceRow, type TracesPage } from "../types";
import { TraceDrawer } from "./TraceDrawer";

type StateFilter = "ALL" | "OK" | "ERROR" | "IN_PROGRESS";
const WINDOWS = [{ value: "all", label: "Time: all", ms: 0 }, { value: "hour", label: "Last hour", ms: 3_600_000 }, { value: "day", label: "Last 24 hours", ms: 86_400_000 }, { value: "week", label: "Last 7 days", ms: 604_800_000 }];
const COLUMNS = [
  { id: "id", label: "Trace ID", width: 150 }, { id: "request", label: "Request", width: 240 }, { id: "response", label: "Response", width: 240 },
  { id: "name", label: "Name", width: 140 }, { id: "duration", label: "Execution time", width: 125 }, { id: "state", label: "State", width: 110 },
  { id: "time", label: "Request time", width: 120 }, { id: "run", label: "Source run", width: 110 },
];

const preview = (s: string | null) => (s ? s.replace(/^"|"$/g, "") : "-");

const RUN_SNIPPET = (runId: string) => `${trackingSetup()}

@mlflow.trace
def answer(question: str) -> str:
    return "..."

with mlflow.start_run(run_id="${runId}"):
    answer("What is MLflow?")  # the trace is linked to this run`;

const TH = "sticky top-0 z-10 border-b border-[var(--line)] bg-[var(--bg)] px-3 text-left text-[12px] font-semibold tracking-wide text-[var(--muted)]";
const TD = "truncate border-b border-[var(--divider)] px-3 py-1";
const CHECK = "size-4 cursor-pointer accent-[var(--accent)]";

/**
 * Traces recorded by MLflow Tracing: filterable table plus a span-tree drawer. For one experiment, or, with `runId`, only the traces
 * linked to that run (the run page's Traces tab).
 */
export function TracesTab({ experimentId, experimentName, runId }: { experimentId: string; experimentName: string; runId?: string }) {
  const [text, setText] = useState("");
  const [search, setSearch] = useState("");
  const [state, setState] = useState<StateFilter>("ALL");
  const [timeWindow, setTimeWindow] = useState("all");
  const [cutoff, setCutoff] = useState<number | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [remove, setRemove] = useState<string[] | null>(null);
  const [more, setMore] = useState<{ pages: TracesPage[]; token: string | null; loading: boolean }>({ pages: [], token: null, loading: false });
  const columns = useMemo(() => COLUMNS.filter((c) => !(runId && c.id === "run")), [runId]);
  const fallback = useCallback((id: string) => COLUMNS.find((c) => c.id === id)?.width ?? 140, []);
  const { width, startDrag } = useColumnWidths(`ml.experiment.${experimentId}.traceWidths`, fallback);

  useEffect(() => {
    const t = setTimeout(() => setSearch(text.trim()), 300);
    return () => clearTimeout(t);
  }, [text]);

  const params = new URLSearchParams({ limit: "50", state });
  if (search) params.set("search", search);
  if (cutoff !== null) params.set("started_after", String(cutoff));
  if (runId) params.set("run_id", runId);
  const query = params.toString();
  const first = useFetch<TracesPage>(`/api/experiments/${enc(experimentId)}/traces?${query}`, more.pages.length ? 0 : 10000);
  // Reset pagination and selection whenever the query or experiment changes.
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { setMore({ pages: [], token: null, loading: false }); setSelected(new Set()); }, [query, experimentId]);

  const rows: TraceRow[] = useMemo(() => [...(first.data?.items ?? []), ...more.pages.flatMap((p) => p.items)], [first.data, more.pages]);
  const nextToken = more.pages.length ? more.token : first.data?.next_page_token ?? null;
  const total = 36 + columns.reduce((n, c) => n + width(c.id), 0);
  const filtering = search !== "" || state !== "ALL" || cutoff !== null;
  const loading = !first.data && !first.error;

  async function loadMore() {
    if (!nextToken) return;
    setMore((m) => ({ ...m, loading: true }));
    try {
      const page = await api<TracesPage>(`/api/experiments/${enc(experimentId)}/traces?${query}&page_token=${enc(nextToken)}`);
      setMore((m) => ({ pages: [...m.pages, page], token: page.next_page_token, loading: false }));
    } catch (e) { toast.error(e); setMore((m) => ({ ...m, loading: false })); }
  }

  async function doDelete(ids: string[]) {
    await api(`/api/experiments/${enc(experimentId)}/traces/delete`, { method: "POST", body: JSON.stringify({ trace_ids: ids }) });
    toast.success(ids.length === 1 ? "Trace deleted" : `Deleted ${ids.length} traces`);
    setRemove(null); setSelected(new Set()); setOpen(null); first.reload();
  }

  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <SearchInput value={text} onValueChange={setText} placeholder="Search traces by name" aria-label="Search traces" wrapperClassName="w-[320px] max-w-full" />
        <Select<StateFilter> aria-label="State" value={state} className="min-w-[140px]" onChange={setState}
          options={[{ value: "ALL", label: "State: all" }, { value: "OK", label: "State: OK" }, { value: "ERROR", label: "State: Error" }, { value: "IN_PROGRESS", label: "State: In progress" }]} />
        <Select aria-label="Request time" value={timeWindow} className="min-w-[150px]" options={WINDOWS.map((w) => ({ value: w.value, label: w.label }))}
          onChange={(v) => { setTimeWindow(v); const ms = WINDOWS.find((w) => w.value === v)?.ms ?? 0; setCutoff(ms ? Date.now() - ms : null); }} />
        <div className="ml-auto flex items-center gap-2">
          {selected.size > 0 && <><span className="text-[var(--muted)]">{selected.size} selected</span><Button variant="danger" onClick={() => setRemove([...selected])}>Delete</Button></>}
          <IconButton label="Refresh" icon={<RefreshCw />} onClick={first.reload} />
        </div>
      </div>

      {first.error && !first.data && <ErrorState title="Could not load traces" message={first.error} onRetry={first.reload} />}
      {loading && (
        <div role="status" aria-label="Loading traces" className="overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--panel)]">
          {Array.from({ length: 7 }, (_, i) => (
            <div key={i} className="flex h-[var(--row-h)] items-center gap-4 border-b border-[var(--divider)] px-3 last:border-b-0">
              <Skeleton className="size-4" /><Skeleton className="h-3 w-28" /><Skeleton className="h-3" style={{ width: `${[30, 22, 36][i % 3]}%` }} /><Skeleton className="ml-auto h-3 w-16" />
            </div>
          ))}
        </div>
      )}

      {first.data && rows.length === 0 && (
        <EmptyState art="list" title={filtering ? "No traces match the filters" : runId ? "No traces for this run" : "No traces yet"}
          description={filtering ? "Try a different name, state or time window."
            : runId ? "Traces record each step of a function call or an LLM or agent request. Traces created while this run is active show up here."
              : <>Traces are recorded when code instrumented with MLflow Tracing logs to this experiment. Point MLflow at this workspace with <code className="mono">mlflow.set_tracking_uri(&quot;{trackingUri()}&quot;)</code> and an access token in <code className="mono">MLFLOW_TRACKING_TOKEN</code>, choose the experiment with <code className="mono">mlflow.set_experiment(&quot;{experimentName}&quot;)</code>, then decorate functions with <code className="mono">@mlflow.trace</code>.</>}
          action={!filtering && runId ? <div className="w-[560px] max-w-full text-left"><CodeBlock maxHeight={260}>{RUN_SNIPPET(runId)}</CodeBlock></div> : undefined} />
      )}

      {rows.length > 0 && (
        <div className="overflow-auto rounded-lg border border-[var(--line)] bg-[var(--panel)] shadow-[var(--shadow-card)]" style={{ maxHeight: "calc(100vh - 300px)" }}>
          <table className="border-separate border-spacing-0 text-[13px]" style={{ tableLayout: "fixed", width: "100%", minWidth: total }}>
            <colgroup><col style={{ width: 36 }} />{columns.map((c) => <col key={c.id} style={{ width: width(c.id) }} />)}</colgroup>
            <thead>
              <tr className="h-[var(--row-h)]">
                <th className={`${TH} pl-3`}>
                  <input type="checkbox" className={CHECK} aria-label="Select all traces" checked={rows.every((r) => selected.has(r.trace_id))} onChange={(e) => setSelected(e.target.checked ? new Set(rows.map((r) => r.trace_id)) : new Set())} />
                </th>
                {columns.map((c) => (
                  <th key={c.id} className={`${TH} relative`}>
                    <span className="truncate">{c.label}</span><ResizeHandle label={c.label} onStart={(e) => startDrag(c.id, width(c.id), e)} />
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.trace_id} className={`h-[var(--row-h)] hover:bg-[var(--hover)] ${selected.has(r.trace_id) ? "bg-[var(--selected)]" : ""}`}>
                  <td className="border-b border-[var(--divider)] pl-3"><input type="checkbox" className={CHECK} aria-label={`Select trace ${r.trace_id}`} checked={selected.has(r.trace_id)}
                    onChange={(e) => setSelected((s) => { const n = new Set(s); if (e.target.checked) n.add(r.trace_id); else n.delete(r.trace_id); return n; })} /></td>
                  <td className={TD}><button type="button" className={`${linkCls} mono max-w-full cursor-pointer truncate text-[12px]`} onClick={() => setOpen(r.trace_id)} title={r.trace_id}>{r.trace_id}</button></td>
                  <td className={TD} title={r.request ?? ""}>{r.content_locked ? <EncryptedLabel /> : preview(r.request)}</td>
                  <td className={TD} title={r.response ?? ""}>{r.content_locked ? <EncryptedLabel /> : preview(r.response)}</td>
                  <td className={TD}>{r.name ?? "-"}</td>
                  <td className={`${TD} tnum`}>{r.duration_ms === null ? "-" : r.duration_ms >= 1000 ? `${fmtNum(r.duration_ms / 1000)} s` : `${r.duration_ms} ms`}</td>
                  <td className={TD}><TraceState state={r.state} /></td>
                  <td className={TD} title={formatDate(r.request_time)}>{timeAgo(r.request_time) || "-"}</td>
                  {!runId && <td className={TD}>{r.run_id ? <Link href={`/experiments/${experimentId}/runs/${r.run_id}`} className={linkCls}>{r.run_id.slice(0, 8)}</Link> : "-"}</td>}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {rows.length > 0 && (
        <div className="flex items-center justify-between py-3 text-[var(--muted)]">
          <span className="tnum">{rows.length} trace{rows.length === 1 ? "" : "s"} loaded{nextToken ? ", more available" : ""}</span>
          {nextToken && <Button onClick={loadMore} loading={more.loading}>Load more</Button>}
        </div>
      )}

      {open && <TraceDrawer traceId={open} onClose={() => setOpen(null)} onDelete={(id) => setRemove([id])} />}
      {remove && (
        <ConfirmDialog title={remove.length === 1 ? "Delete trace?" : `Delete ${remove.length} traces?`} confirmLabel="Delete"
          message="Traces are permanently deleted from the tracking server. This cannot be undone."
          onCancel={() => setRemove(null)} onConfirm={() => doDelete(remove)} />
      )}
    </div>
  );
}
