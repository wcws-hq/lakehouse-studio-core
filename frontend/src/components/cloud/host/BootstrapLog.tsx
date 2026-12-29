// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "@/app/lib";
import { fmtTime } from "@/components/admin/ui";
import { Button, toast } from "@/components/shell";
import type { BootstrapPoll, BootstrapRun } from "../types";
import { Notice, useAction } from "./shared";

export const COMPONENT_LABEL: Record<string, string> = { duckdb: "DuckDB and dbt", postgres: "PostgreSQL", spark: "Spark" };

const TITLE: Record<BootstrapRun["status"], string> = { running: "is running", success: "succeeded", failed: "failed", cancelled: "was cancelled" };
const TONE: Record<BootstrapRun["status"], "info" | "ok" | "err" | "warn"> = { running: "info", success: "ok", failed: "err", cancelled: "warn" };

/** Colour of one log line: step headers in the accent, failures in the error colour, passed checks in the success colour. */
function lineClass(line: string): string | undefined {
  if (line.startsWith("=== ")) return "font-semibold text-[var(--accent-text)]";
  if (/\bFAILED\b|^Bootstrap failed/.test(line)) return "text-[var(--err)]";
  if (/check passed|^Bootstrap succeeded/.test(line)) return "text-[var(--ok)]";
  return undefined;
}

/**
 * Live log of one bootstrap run. Mount it with `key={runId}`: it polls from the last returned offset every second
 * while the run is running and stops once the run succeeded, failed or was cancelled.
 */
export default function BootstrapLog({ hostId, runId, onSettled }: { hostId: string; runId: number; onSettled: () => void }) {
  const [text, setText] = useState("");
  const [run, setRun] = useState<BootstrapRun | null>(null);
  const [error, setError] = useState<string | null>(null);
  const offset = useRef(0);
  const stick = useRef(true);
  const box = useRef<HTMLDivElement>(null);
  const settled = useRef(onSettled);
  const cancel = useAction();

  useEffect(() => { settled.current = onSettled; });

  useEffect(() => {
    let alive = true;
    let sawRunning = false;
    let timer: number | undefined;
    const tick = async () => {
      let again = true;
      try {
        const poll = await api<BootstrapPoll>(`/api/remote/hosts/${hostId}/bootstrap/${runId}?offset=${offset.current}`);
        if (!alive) return;
        if (poll.log) setText((t) => t + poll.log);
        offset.current = poll.next_offset;
        setRun(poll.run);
        setError(null);
        if (poll.run.status === "running") sawRunning = true;
        else { again = false; if (sawRunning) settled.current(); }
      } catch (e) {
        if (!alive) return;
        setError((e as Error).message);
      }
      if (alive && again) timer = window.setTimeout(tick, 1000);
    };
    void tick();
    return () => { alive = false; window.clearTimeout(timer); };
  }, [hostId, runId]);

  useEffect(() => {
    const el = box.current;
    if (el && stick.current) el.scrollTop = el.scrollHeight;
  }, [text]);

  const lines = useMemo(() => (text ? text.replace(/\n$/, "").split("\n") : []), [text]);
  const status = run?.status;
  return (
    <div className="space-y-3">
      {error && <Notice tone="err">{error}</Notice>}
      {run && (
        <Notice tone={TONE[run.status]} title={`Run #${run.id} ${TITLE[run.status]}`}>
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
            <span>{run.components.map((c) => COMPONENT_LABEL[c] ?? c).join(", ")}</span>
            <span className="text-[var(--muted)]">Started {fmtTime(run.started_at)} by {run.actor}</span>
            {run.ended_at && <span className="text-[var(--muted)]">Ended {fmtTime(run.ended_at)}</span>}
            {run.status === "running" && (
              <Button className="ml-auto" variant="danger" size="sm" loading={cancel.busy}
                onClick={() => void cancel.run(async () => { await api(`/api/remote/hosts/${hostId}/bootstrap/${runId}/cancel`, { method: "POST" }); toast.success("Cancel requested"); })}>
                {cancel.busy ? "Cancelling" : "Cancel"}
              </Button>
            )}
          </div>
          {run.error && <div className="mono mt-2 whitespace-pre-wrap break-words text-[13px]">{run.error}</div>}
        </Notice>
      )}
      <div ref={box} role="log" aria-label="Setup log" tabIndex={0}
        onScroll={(e) => { const el = e.currentTarget; stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24; }}
        className="mono h-80 overflow-auto rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3 text-[12.5px] leading-5 text-[var(--text)]">
        {lines.length > 0
          ? lines.map((l, i) => <div key={i} className={`whitespace-pre-wrap break-words ${lineClass(l) ?? ""}`}>{l || "\u00a0"}</div>)
          : <span className="text-[var(--muted)]">{status && status !== "running" ? "This run produced no output." : "Waiting for output..."}</span>}
      </div>
    </div>
  );
}
