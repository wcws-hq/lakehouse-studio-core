// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { EvalRunRecord, EvalRunStatus } from "../types";

export const ACTIVE_EVAL: EvalRunStatus[] = ["queued", "running"];

/** Documents done and total of a running evaluation, from the free form `progress` of the record. */
function progressOf(run: Pick<EvalRunRecord, "progress" | "status">): { done: number; total: number } | null {
  const p = run.progress ?? {};
  const total = p.total ?? p.examples ?? p.n ?? 0;
  const done = p.done ?? p.completed ?? p.processed ?? 0;
  return total > 0 ? { done: Math.min(done, total), total } : null;
}

/** A thin bar with "done of total" next to it; plain text while the total is not known yet. */
export function EvalProgressBar({ run }: { run: Pick<EvalRunRecord, "progress" | "status"> }) {
  const prog = progressOf(run);
  if (!prog) return <span className="text-[12px] text-[var(--muted)]">{run.status === "queued" ? "Waiting to start" : "Starting"}</span>;
  const share = Math.round((prog.done / prog.total) * 100);
  return (
    <span className="inline-flex min-w-0 items-center gap-2" role="progressbar" aria-label="Evaluation progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={share}>
      <span className="h-1.5 w-24 shrink-0 overflow-hidden rounded-full bg-[var(--surface-4)]"><span className="block h-full rounded-full bg-[var(--accent)]" style={{ width: `${Math.max(2, share)}%` }} /></span>
      <span className="text-[12px] tabular-nums text-[var(--muted)]">{prog.done} of {prog.total}</span>
    </span>
  );
}
