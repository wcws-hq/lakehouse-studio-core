// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { CircleX, Route, Workflow } from "lucide-react";
import { Badge, Button, EmptyState, SearchInput } from "@/components/shell";
import { Segmented, StatusBadge, fmtDuration, useFetch, usePagedFetch } from "./ui";
import { FilterMenu, MultiSelectMenu, useNow } from "./extra";
import { JobsHeader } from "./JobsHeader";
import { Histogram } from "./Histogram";
import { DataGrid, type GridColumn, type GridSort } from "./table";
import { errorCode, fmtStart, runParameters } from "./runMeta";
import { RunAsCell } from "./RunAs";
import { runDuration, startOf, triggerLabel, type Job, type Meta, type Run } from "./types";

/** Run status filters: each maps to the stored run statuses it matches. */
const STATUS_FILTERS: { value: string; label: string; statuses: string[] }[] = [
  { value: "active", label: "Active", statuses: ["pending", "running"] },
  { value: "completed", label: "Completed", statuses: ["success", "failed", "cancelled", "skipped"] },
  { value: "success", label: "Succeeded", statuses: ["success"] },
  { value: "failed", label: "Failed", statuses: ["failed"] },
  { value: "skipped", label: "Skipped", statuses: ["skipped"] },
  { value: "cancelled", label: "Canceled", statuses: ["cancelled"] },
];

const HOUR = 3_600_000;
const pad = (n: number) => String(n).padStart(2, "0");

/** Epoch ms formatted for an `<input type="datetime-local">` in the browser's timezone. */
function toLocalInput(ms: number) {
  const d = new Date(ms);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function DateField({ label, value, onChange }: { label: string; value: string; onChange: (v: string) => void }) {
  return (
    <label className="flex h-full min-h-8 items-center gap-2 pl-3 pr-2">
      <span className="text-[var(--muted)]">{label}</span>
      <input type="datetime-local" aria-label={`${label} time`} value={value} onChange={(e) => onChange(e.target.value)} className="bg-transparent outline-none" />
      <button type="button" aria-label={`Clear ${label.toLowerCase()} time`} title="Clear" disabled={!value} onClick={() => onChange("")}
        className="flex text-[var(--muted)] enabled:cursor-pointer enabled:hover:text-[var(--text)] disabled:opacity-30"><CircleX size={14} /></button>
    </label>
  );
}

const SORTERS: Record<string, (r: Run, now: number) => string | number> = {
  start: (r) => startOf(r),
  name: (r) => r.job_name.toLowerCase(),
  duration: (r, now) => runDuration(r, now) ?? -1,
};

export function RunsList() {
  const router = useRouter();
  const [names, setNames] = useState<string[]>([]);
  const [kind, setKind] = useState<"all" | "job" | "pipeline">("all");
  const [runAs, setRunAs] = useState<string[]>([]);
  const [start, setStart] = useState(() => toLocalInput(Date.now() - 48 * HOUR));
  const [end, setEnd] = useState("");
  const [statuses, setStatuses] = useState<string[]>([]);
  const [codes, setCodes] = useState<string[]>([]);
  const [runId, setRunId] = useState("");
  const [sort, setSort] = useState<GridSort>({ id: "start", dir: "desc" });
  const now = useNow(3000);

  // "/" jumps to the Run ID filter.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "/" || e.metaKey || e.ctrlKey || e.altKey) return;
      const t = e.target as HTMLElement;
      if (t.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName)) return;
      e.preventDefault();
      document.getElementById("runs-run-id")?.focus();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const startMs = start ? new Date(start).getTime() : null;
  const endMs = end ? new Date(end).getTime() : null;
  const params = new URLSearchParams({ page_size: "500" });
  if (kind !== "all") params.set("kind", kind);
  if (startMs != null) params.set("start", String(startMs));
  if (endMs != null) params.set("end", String(endMs));
  if (statuses.length) params.set("status", [...new Set(STATUS_FILTERS.filter((f) => statuses.includes(f.value)).flatMap((f) => f.statuses))].join(","));

  const meta = useFetch<Meta>("/api/jobs/meta");
  const jobs = useFetch<Job[]>("/api/jobs");
  const runs = usePagedFetch<Run>(`/api/jobs/runs?${params}`, 3000);

  const matching = useMemo(() => {
    if (!runs.data) return null;
    const id = runId.trim();
    return runs.data.filter((r) =>
      (!id || String(r.id).includes(id)) &&
      (names.length === 0 || names.includes(r.job_name)) &&
      (runAs.length === 0 || runAs.includes(r.run_as)));
  }, [runs.data, runId, names, runAs]);

  const codeCounts = useMemo(() => {
    const counts: Record<string, number> = {};
    for (const r of matching ?? []) { const c = errorCode(r); if (c) counts[c] = (counts[c] ?? 0) + 1; }
    return counts;
  }, [matching]);

  const rows = useMemo(() => {
    if (!matching) return null;
    const out = codes.length ? matching.filter((r) => codes.includes(errorCode(r) ?? "")) : [...matching];
    const key = SORTERS[sort.id];
    out.sort((a, b) => {
      const x = key(a, now);
      const y = key(b, now);
      return (x < y ? -1 : x > y ? 1 : 0) * (sort.dir === "asc" ? 1 : -1);
    });
    return out;
  }, [matching, codes, sort, now]);

  const from = startMs ?? (rows?.length ? Math.min(...rows.map(startOf)) : now - 48 * HOUR);
  const to = endMs ?? now;

  const columns = useMemo<GridColumn<Run>[]>(() => [
    { id: "start", label: "Start time", width: 200, minWidth: 168, required: true, sortable: true, info: "When the run started, or when it was queued if it has not started yet",
      cell: (r) => <Link href={`/jobs/${r.job_id}/runs/${r.id}`} className="font-medium text-[var(--link)] hover:underline" onClick={(e) => e.stopPropagation()}>{fmtStart(startOf(r))}</Link> },
    { id: "run_id", label: "Run ID", width: 100, defaultVisible: false, cell: (r) => r.id },
    { id: "name", label: "Name", width: 179, minWidth: 84, sortable: true,
      cell: (r) => <Link href={`/jobs/${r.job_id}`} title={r.job_name} className="text-[var(--link)] hover:underline" onClick={(e) => e.stopPropagation()}>{r.job_name}</Link> },
    { id: "type", label: "Type", width: 160, minWidth: 108,
      cell: (r) => r.kind === "pipeline" ? <Badge tone="violet" icon={<Route />}>ETL pipeline</Badge> : <Badge tone="info" icon={<Workflow />}>Job</Badge> },
    { id: "run_as", label: "Run as", width: 220, minWidth: 72, cell: (r) => <RunAsCell run={r} /> },
    { id: "launched", label: "Launched", width: 160, minWidth: 84, cell: (r) => triggerLabel(r.trigger) },
    { id: "duration", label: "Duration", width: 160, minWidth: 76, align: "right", sortable: true, cell: (r) => fmtDuration(runDuration(r, now)) },
    { id: "status", label: "Status", width: 124, minWidth: 118, cell: (r) => <StatusBadge status={r.status} /> },
    { id: "error", label: "Error code", width: 160, minWidth: 52, cell: (r) => errorCode(r) ?? "-" },
    { id: "params", label: "Run parameters", width: 160, minWidth: 52, cell: (r) => <span title={runParameters(r)}>{runParameters(r) || "-"}</span> },
  ], [now]);

  const filtering = names.length > 0 || kind !== "all" || runAs.length > 0 || end !== "" || statuses.length > 0 || codes.length > 0 || runId !== "";
  const clearFilters = () => { setNames([]); setKind("all"); setRunAs([]); setEnd(""); setStatuses([]); setCodes([]); setRunId(""); };

  return (
    <div className="p-4">
      <JobsHeader active="runs" />

      <div className="mb-3 flex min-w-0 flex-wrap items-center gap-2">
        <FilterMenu title="Name" searchLabel="Filter by name or job ID" options={(jobs.data ?? []).map((j) => ({ value: j.name, label: j.name }))} value={names} onChange={setNames} />
        <Segmented label="Type" value={kind} onChange={setKind} options={[{ value: "all", label: "All" }, { value: "job", label: "Jobs" }, { value: "pipeline", label: "Pipelines" }]} />
        <FilterMenu title="Run as" options={(meta.data?.run_as ?? []).map((u) => ({ value: u, label: u === meta.data?.user ? `Me (${u})` : u }))} value={runAs} onChange={setRunAs} />
        <div className="flex h-8 items-center rounded border border-[var(--control-border)] bg-[var(--surface-2)] focus-within:border-[var(--accent)] focus-within:shadow-[0_0_0_3px_var(--ring)] max-sm:h-auto max-sm:w-full max-sm:flex-col max-sm:items-stretch">
          <DateField label="Start" value={start} onChange={setStart} />
          <span className="h-full w-px bg-[var(--divider)] max-sm:h-px max-sm:w-full" />
          <DateField label="End" value={end} onChange={setEnd} />
        </div>
        <MultiSelectMenu title="Run status" options={STATUS_FILTERS.map((f) => ({ value: f.value, label: f.label }))} value={statuses} onChange={setStatuses} />
        <SearchInput id="runs-run-id" aria-label="Run ID" placeholder="Run ID" value={runId} onValueChange={setRunId} wrapperClassName="w-[132px]!" />
        <FilterMenu title="Error code" options={Object.entries(codeCounts).map(([c, n]) => ({ value: c, label: `${c}: ${n}` }))} value={codes} onChange={setCodes} emptyText="No failed runs in the selection" />
      </div>

      <div className="mb-4 rounded-xl border border-[var(--divider)] bg-[var(--panel)] px-3 pt-2"><Histogram runs={rows ?? []} from={from} to={to} /></div>

      <DataGrid<Run> storageKey="runs" columns={columns} rows={rows} rowKey={(r) => String(r.id)} rowHeight={33}
        sort={sort} onSort={(id) => setSort((s) => ({ id, dir: s.id === id && s.dir === "desc" ? "asc" : "desc" }))}
        error={runs.error} onRetry={runs.reload}
        onRowClick={(r) => router.push(`/jobs/${r.job_id}/runs/${r.id}`)}
        empty={filtering
          ? <EmptyState art="search" title="No runs match these filters" description="Widen the time range or clear the filters to see more runs." action={<Button onClick={clearFilters}>Clear filters</Button>} />
          : <EmptyState art="chart" title="No runs in this time range" description="Runs appear here as soon as a job starts. Move the start time back to look further into the past." />} />
      {runs.hasMore && (
        <div className="mt-3 flex justify-center">
          <Button loading={runs.loadingMore} onClick={() => void runs.loadMore()}>Load more runs</Button>
        </div>
      )}
    </div>
  );
}
