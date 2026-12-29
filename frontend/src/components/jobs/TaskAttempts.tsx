// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Clock } from "lucide-react";
import { Table, type Column } from "@/components/shell";
import { StatusBadge, fmtDuration, fmtTime } from "./ui";
import type { Attempt, TaskRun } from "./types";

/** Epoch ms the task is waiting for before its next attempt; null when it is not waiting in backoff. */
export function retryAt(task: TaskRun): number | null {
  const last = task.attempts[task.attempts.length - 1];
  return task.status === "running" && last?.status === "failed" && last.retry_at != null ? last.retry_at : null;
}

/** Shown while a task waits between attempts: when the next one starts, with a countdown that follows `now`. */
export function RetryWait({ task, now }: { task: TaskRun; now: number }) {
  const at = retryAt(task);
  if (at == null) return null;
  return (
    <div className="mb-3 flex items-center gap-2 rounded-lg border border-[var(--warn)] bg-[var(--warn-bg)] px-3 py-2" role="status">
      <Clock size={16} className="shrink-0 text-[var(--warn)]" aria-hidden />
      <span>Waiting to retry at <b>{fmtTime(at)}</b>{at > now ? ` (in ${fmtDuration(Math.ceil((at - now) / 1000) * 1000)})` : ", starting now"}</span>
    </div>
  );
}

/** Time of day with seconds: the date is the run's, and the full stamp is in the tooltip. */
const clock = (ms: number | null) => (ms ? new Date(ms).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit", second: "2-digit" }) : "-");

const COLUMNS: Column<Attempt>[] = [
  { key: "attempt", header: "Attempt", width: "9%", cell: (a) => a.attempt },
  { key: "status", header: "Status", width: "13%", cell: (a) => <StatusBadge status={a.status} /> },
  { key: "start", header: "Started", width: "14%", cell: (a) => <span title={fmtTime(a.started_at)}>{clock(a.started_at)}</span> },
  { key: "end", header: "Ended", width: "14%", cell: (a) => <span title={fmtTime(a.ended_at)}>{clock(a.ended_at)}</span> },
  { key: "delay", header: "Waited before", width: "11%", cell: (a) => (a.attempt === 1 ? "-" : fmtDuration(a.delay_ms)) },
  { key: "error", header: "Error", cell: (a) => (
    <span title={[a.error, a.retry_note].filter(Boolean).join("\n") || undefined}>
      {a.error && <span className="text-[var(--err)]">{a.error}</span>}
      {a.retry_note && <span className="block text-[12px] text-[var(--muted)]">{a.retry_note}</span>}
    </span>) },
];

/** One row per attempt of a task, with the wait before it and why no further attempt followed. */
export function AttemptsTable({ attempts }: { attempts: Attempt[] }) {
  if (attempts.length === 0) return null;
  return (
    <div>
      <h4 className="mb-2 font-semibold">Attempts</h4>
      <div className="overflow-hidden rounded-xl border border-[var(--divider)] bg-[var(--panel)]">
        <Table<Attempt> columns={COLUMNS} rows={attempts} rowKey={(a) => String(a.attempt)} />
      </div>
    </div>
  );
}
