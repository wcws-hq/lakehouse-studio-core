// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Badge } from "@/components/shell";
import type { VectorIndex } from "./types";

function ProgressBar({ done, total }: { done: number; total: number }) {
  const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0;
  return (
    <span className="flex items-center gap-2">
      <span role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct} className="h-1.5 w-20 overflow-hidden rounded-full bg-[var(--tag-bg)]">
        <span className="block h-full rounded-full bg-[image:var(--grad-primary)] transition-[width]" style={{ width: `${pct}%` }} />
      </span>
      <span className="text-[12px] text-[var(--muted)]">{total > 0 ? `${done.toLocaleString()} / ${total.toLocaleString()}` : "Starting"}</span>
    </span>
  );
}

/** Index status: a badge, plus a progress bar while it is building or syncing, and the error text for failed indexes. */
export function StatusCell({ index }: { index: VectorIndex }) {
  if (index.status === "building") {
    return <span className="flex items-center gap-2"><Badge tone="info" dot>Building</Badge><ProgressBar done={index.progress?.done ?? 0} total={index.progress?.total ?? 0} /></span>;
  }
  if (index.status === "error") return <span title={index.error ?? undefined}><Badge tone="err" dot>Error</Badge></span>;
  return <Badge tone="ok" dot>Ready</Badge>;
}
