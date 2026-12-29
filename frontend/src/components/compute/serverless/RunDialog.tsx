// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState } from "react";
import { API, api } from "@/app/lib";
import { Badge, Button, Dialog, Spinner, toast } from "@/components/shell";
import { fmtBytes } from "@/components/admin/ui";
import { duration, stamp } from "./format";
import { RunStatusBadge } from "./StateBadge";
import { ACTIVE_RUN, type Run, type RunLog } from "./types";
import { errText } from "./useLoad";

/** One run: status, log streamed every second while it is active, output files and cancel. */
export default function RunDialog({ runId, onClose, onChanged }: { runId: number; onClose: () => void; onChanged?: () => void }) {
  const [run, setRun] = useState<Run | null>(null);
  const [log, setLog] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [cancelling, setCancelling] = useState(false);
  const offset = useRef(0);
  const pre = useRef<HTMLPreElement>(null);
  const stick = useRef(true);
  const active = !run || ACTIVE_RUN.includes(run.status);

  useEffect(() => {
    let alive = true;
    let inflight = false;
    const poll = async () => {
      if (inflight) return;
      inflight = true;
      try {
        const r = await api<RunLog>(`/api/serverless/runs/${runId}?offset=${offset.current}`);
        if (!alive) return;
        offset.current = r.next_offset;
        if (r.log) setLog((l) => l + r.log);
        setRun(r.run);
        setError(null);
      } catch (e) {
        if (alive) setError(errText(e));
      } finally {
        inflight = false;
      }
    };
    poll();
    const timer = active ? setInterval(poll, 1000) : undefined;
    return () => { alive = false; clearInterval(timer); };
  }, [runId, active]);

  useEffect(() => {
    if (run && !active) onChanged?.();
  }, [run, active, onChanged]);

  useEffect(() => {
    const el = pre.current;
    if (el && stick.current) el.scrollTop = el.scrollHeight;
  }, [log]);

  const cancel = async () => {
    setCancelling(true);
    try {
      await api(`/api/serverless/runs/${runId}/cancel`, { method: "POST" });
      toast.success("Cancelling run");
    } catch (e) {
      toast.error(e);
    }
    setCancelling(false);
  };

  return (
    <Dialog title={`Run #${runId}${run?.label ? `: ${run.label}` : ""}`} width={860} onClose={onClose}
      footer={<>
        {run && active && <Button variant="danger" loading={cancelling} onClick={cancel}>Cancel run</Button>}
        <Button onClick={onClose}>Close</Button>
      </>}>
      {!run && !error && <div className="flex justify-center py-8"><Spinner size={20} /></div>}
      {run && (
        <div className="flex flex-col gap-3">
          <dl className="grid grid-cols-[repeat(auto-fit,minmax(150px,1fr))] gap-x-4 gap-y-2">
            <div><dt className="text-[var(--muted)]">Status</dt><dd className="mt-0.5"><RunStatusBadge status={run.status} /></dd></div>
            <div><dt className="text-[var(--muted)]">Type</dt><dd className="mt-0.5">{run.kind}</dd></div>
            <div><dt className="text-[var(--muted)]">Started</dt><dd className="mt-0.5">{run.started_at ? stamp(run.started_at) : "Not started"}</dd></div>
            <div><dt className="text-[var(--muted)]">Duration</dt><dd className="mt-0.5">{duration(run.started_at ?? run.queued_at, run.ended_at) || "None"}</dd></div>
            <div><dt className="text-[var(--muted)]">Worker</dt><dd className="mt-0.5">{run.cold_start ? <Badge tone="info">Cold start</Badge> : run.started_at ? "Warm worker" : "Not assigned"}</dd></div>
            <div><dt className="text-[var(--muted)]">Started by</dt><dd className="mt-0.5">{run.actor ?? "Unknown"}</dd></div>
          </dl>
          {run.job_run_id != null && <p>Job run #{run.job_run_id}{run.task_key ? `, task ${run.task_key}` : ""}</p>}
          {run.error && <div role="alert" className="text-[var(--err)]">{run.error}</div>}
          <pre ref={pre} aria-label="Run log" onScroll={(e) => { const t = e.currentTarget; stick.current = t.scrollHeight - t.scrollTop - t.clientHeight < 24; }}
            className="h-[320px] overflow-auto whitespace-pre-wrap break-words rounded border border-[var(--border)] p-3 font-mono text-[12px] leading-[18px]">
            {log || (active ? "Waiting for output..." : "This run wrote no log output.")}
          </pre>
          <div>
            <div className="mb-1 font-semibold">Output files</div>
            {run.artifacts.length === 0 ? <span className="text-[var(--muted)]">{active ? "Files appear when the run finishes." : "This run produced no output files."}</span> : (
              <ul className="flex flex-col gap-1">
                {run.artifacts.map((a) => (
                  <li key={a.name}>
                    <a href={`${API}/api/serverless/runs/${run.id}/artifacts/${encodeURIComponent(a.name)}`} download className="text-[var(--link)] hover:underline">{a.name}</a>
                    <span className="ml-2 text-[var(--muted)]">{fmtBytes(a.size)}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      )}
      {error && <div role="alert" className="mt-3 text-[var(--err)]">{error}</div>}
    </Dialog>
  );
}
