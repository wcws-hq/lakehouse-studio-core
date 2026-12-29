// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { ChevronLeft, ChevronRight, GitCompare, Play, Square } from "lucide-react";
import { Button, EmptyState, IconButton, Table, toast, type Column } from "@/components/shell";
import { send, useDocAccess, useFetch } from "../api";
import { projectHref } from "../ProjectShell";
import { Card, LoadError, StatusChip, fmtMs, fmtPct, whenShort } from "../ui";
import type { EvalRunRecord, EvalSetRecord, Page } from "../types";
import { CompareDialog } from "./CompareDialog";
import { readMetrics } from "./metrics";
import { ACTIVE_EVAL, EvalProgressBar } from "./RunProgress";
import { GateChip } from "./shared";

const PAGE = 25;
const POLL_MS = 3000;

/** Schema, taxonomy and model of a run, as "name@version". */
function versionLines(run: EvalRunRecord): string[] {
  const v = run.versions;
  return [v.schema_ref && `${v.schema_ref.name}@${v.schema_ref.version}`, v.taxonomy_ref && `${v.taxonomy_ref.name}@${v.taxonomy_ref.version}`, v.model].filter((x): x is string => !!x);
}

/** The Runs tab of an evaluation set: every run with its key numbers, selection of two runs for Compare, and the button that starts a new one. */
export function RunsTab({ set, onStartRun, refreshKey }: { set: EvalSetRecord; onStartRun: () => void; refreshKey: number }) {
  const access = useDocAccess();
  const [offset, setOffset] = useState(0);
  const [picked, setPicked] = useState<string[]>([]);
  const [comparing, setComparing] = useState(false);
  const [stopping, setStopping] = useState<string | null>(null);
  const [interval, setIntervalMs] = useState(0);
  const runs = useFetch<Page<EvalRunRecord>>(`/api/docintel/eval/sets/${encodeURIComponent(set.id)}/runs?limit=${PAGE}&offset=${offset}`, interval);
  const reloadRuns = runs.reload;
  useEffect(() => { if (refreshKey > 0) reloadRuns(); }, [refreshKey, reloadRuns]);
  const rows = runs.data?.items ?? [];
  const total = runs.data?.total ?? 0;
  const anyActive = rows.some((r) => ACTIVE_EVAL.includes(r.status));
  if (anyActive !== interval > 0) setIntervalMs(anyActive ? POLL_MS : 0);

  const toggle = (id: string) => setPicked((cur) => (cur.includes(id) ? cur.filter((x) => x !== id) : cur.length >= 2 ? [cur[1], id] : [...cur, id]));
  const chosen = rows.filter((r) => picked.includes(r.id)).sort((x, y) => x.created_at.localeCompare(y.created_at));

  async function cancel(run: EvalRunRecord) {
    setStopping(run.id);
    try {
      await send("POST", `/api/docintel/eval/runs/${encodeURIComponent(run.id)}/cancel`);
      toast.info("Canceling the evaluation run");
      runs.reload();
    } finally { setStopping(null); }
  }

  const columns: Column<EvalRunRecord>[] = [
    { key: "pick", header: <span className="sr-only">Select for comparison</span>, width: "40px", cell: (r) => (
      <input type="checkbox" className="size-4 cursor-pointer accent-[var(--accent)]" aria-label={`Select ${r.name || "run"} from ${whenShort(r.created_at)} for comparison`}
        checked={picked.includes(r.id)} onChange={() => toggle(r.id)} />
    ) },
    { key: "name", header: "Run", width: "20%", cell: (r) => (
      <Link href={projectHref(set.project_id, "evaluation", set.id, "runs", r.id)} className="block truncate font-medium text-[var(--accent-text)] hover:underline" title={r.name || r.id}>{r.name || `Run ${r.id.slice(-6)}`}</Link>
    ) },
    { key: "status", header: "Status", width: "250px", cell: (r) => (ACTIVE_EVAL.includes(r.status)
      ? <span className="flex items-center gap-2"><StatusChip status={r.status} /><EvalProgressBar run={r} /></span> : <StatusChip status={r.status} />) },
    { key: "versions", header: "Versions used", cell: (r) => {
      const lines = versionLines(r);
      return lines.length ? <span className="block truncate text-[12px]" title={lines.join(", ")}>{lines.join(", ")}</span> : <span className="text-[var(--muted)]">-</span>;
    } },
    { key: "metrics", header: "Key metrics", width: "250px", cell: (r) => {
      if (r.status !== "succeeded") return <span className="text-[var(--muted)]">-</span>;
      const m = readMetrics(r);
      const parts = [m.micro?.f1 != null && `F1 ${fmtPct(m.micro.f1, 1)}`, m.labelAccuracy != null && `Labels ${fmtPct(m.labelAccuracy, 1)}`, m.latency?.p95 != null && `p95 ${fmtMs(m.latency.p95)}`].filter(Boolean);
      return <span className="block truncate text-[12px] tabular-nums" title={parts.join(", ")}>{parts.join("  ") || "-"}</span>;
    } },
    { key: "gate", header: "Gate", width: "150px", cell: (r) => <GateChip gate={r.gate} status={r.status} /> },
    { key: "created", header: "Created", width: "160px", cell: (r) => <span title={`By ${r.created_by || "unknown"}`}>{whenShort(r.created_at)}</span> },
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "56px", align: "right", cell: (r) => (ACTIVE_EVAL.includes(r.status)
      ? <IconButton label={`Cancel ${r.name || "run"}`} icon={<Square />} size="sm" disabled={!access?.run || stopping === r.id} onClick={() => void cancel(r)} /> : null) },
  ];

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="min-w-0 flex-1 text-[var(--muted)]">{picked.length === 2 ? "Two runs selected." : "Select two runs to compare them."}</span>
        <Button icon={<GitCompare />} disabled={chosen.length !== 2} onClick={() => setComparing(true)}>Compare</Button>
        <Button variant="primary" icon={<Play />} disabled={!access?.run} title={access && !access.run ? "Your role cannot run evaluations" : undefined} onClick={onStartRun}>Run evaluation</Button>
      </div>
      {runs.error ? <LoadError title="The runs could not be loaded" message={runs.error} onRetry={runs.reload} />
        : runs.data && total === 0 ? (
          <EmptyState art="chart" title="No runs yet" description="A run scores every example of the set with the schema and taxonomy, then checks the gate. Start one to see accuracy, calibration and latency."
            action={access?.run ? <Button variant="primary" icon={<Play />} onClick={onStartRun}>Run evaluation</Button> : undefined} />
        ) : (
          <Card flush>
            <Table columns={columns} rows={rows} rowKey={(r) => r.id} loading={!runs.data} minWidth={1060}
              rowClassName={(r) => (picked.includes(r.id) ? "bg-[var(--selected)]" : undefined)} />
            {total > PAGE && (
              <div className="flex items-center justify-end gap-2 border-t border-[var(--divider)] px-3 py-2 text-[12px] text-[var(--muted)]">
                <span>{offset + 1} to {Math.min(offset + PAGE, total)} of {total}</span>
                <IconButton label="Previous page" icon={<ChevronLeft />} size="sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))} />
                <IconButton label="Next page" icon={<ChevronRight />} size="sm" disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)} />
              </div>
            )}
          </Card>
        )}
      {comparing && chosen.length === 2 && <CompareDialog a={chosen[0]} b={chosen[1]} projectId={set.project_id} onClose={() => setComparing(false)} />}
    </div>
  );
}
