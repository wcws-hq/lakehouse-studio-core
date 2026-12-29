// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { BatchRecord, BatchStatus } from "../types";
import { fmtNum, parseTime } from "../ui";

/** Statuses in which the batch is still moving by itself, so a page showing it refreshes. */
export const LIVE_BATCH: BatchStatus[] = ["queued", "running", "cancelling"];

/** A batch whose numbers still change: a live status, or paused with items that are still finishing. */
export function isMoving(batch: Pick<BatchRecord, "status" | "counts">): boolean {
  return LIVE_BATCH.includes(batch.status) || (batch.counts.running ?? 0) > 0;
}

/** Statuses from which Resume continues the batch. */
export const RESUMABLE_BATCH: BatchStatus[] = ["paused", "interrupted"];
export const BATCH_STATUSES: BatchStatus[] = ["queued", "running", "paused", "cancelling", "cancelled", "succeeded", "failed", "interrupted"];

/** Items that are no longer waiting or running. */
export function finishedCount(counts: BatchRecord["counts"]): number {
  return (counts.succeeded ?? 0) + (counts.failed ?? 0) + (counts.skipped ?? 0);
}

/** Where a batch reads its documents from, in a phrase ("*.pdf in main.default.docs/inbox"). */
export function sourceSummary(source: BatchRecord["source"]): string {
  switch (source.kind) {
    case "volume": return `${source.pattern && source.pattern !== "*" ? `${source.pattern} in ` : "Files in "}${source.path ?? "a volume"}${source.recursive === false ? "" : " and subfolders"}`;
    case "table": return `Column ${source.column ?? "?"} of ${source.table ?? "a table"}`;
    case "paths": return `${fmtNum(source.paths?.length ?? 0)} listed path${source.paths?.length === 1 ? "" : "s"}`;
    case "documents": return `${fmtNum(source.document_ids?.length ?? 0)} project document${source.document_ids?.length === 1 ? "" : "s"}`;
    default: return "Unknown source";
  }
}

/** Finished items per minute since the batch started (until it ended, or now while it runs); null before anything finished. */
export function throughputPerMinute(batch: BatchRecord, now = Date.now()): number | null {
  const start = parseTime(batch.started_at);
  const done = finishedCount(batch.counts);
  if (!start || done === 0) return null;
  const end = parseTime(batch.finished_at)?.getTime() ?? now;
  const minutes = (end - start.getTime()) / 60000;
  return minutes > 0 ? done / minutes : null;
}

/** Time left at the current pace, in milliseconds; null unless the batch runs and has finished something. */
export function etaMs(batch: BatchRecord, now = Date.now()): number | null {
  if (batch.status !== "running") return null;
  const rate = throughputPerMinute(batch, now);
  const left = (batch.counts.pending ?? 0) + (batch.counts.running ?? 0);
  return rate && left > 0 ? (left / rate) * 60000 : null;
}

export function fmtRate(perMinute: number | null): string {
  if (perMinute === null) return "-";
  return `${perMinute >= 10 ? perMinute.toFixed(0) : perMinute.toFixed(1)}/min`;
}

/**
 * Stacked bar of a batch: succeeded, skipped, failed and running as shares of the total. Screen readers get the finished share as a meter.
 * `slim` is the table version without the numbers.
 */
export function BatchProgress({ counts, slim }: { counts: BatchRecord["counts"]; slim?: boolean }) {
  const total = counts.total ?? 0;
  const part = (n: number | undefined) => (total > 0 ? ((n ?? 0) / total) * 100 : 0);
  const done = total > 0 ? Math.round((finishedCount(counts) / total) * 100) : 0;
  return (
    <span className="flex min-w-0 items-center gap-2" role="progressbar" aria-label="Batch progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={done}>
      <span className={`flex ${slim ? "h-1.5" : "h-2.5"} min-w-[72px] flex-1 overflow-hidden rounded-full bg-[var(--surface-4)]`}>
        <span className="h-full bg-[var(--ok)]" style={{ width: `${part(counts.succeeded)}%` }} />
        <span className="h-full bg-[var(--faint)]" style={{ width: `${part(counts.skipped)}%` }} />
        <span className="h-full bg-[var(--err)]" style={{ width: `${part(counts.failed)}%` }} />
        <span className="h-full bg-[var(--accent)] opacity-70" style={{ width: `${part(counts.running)}%` }} />
      </span>
      <span className="w-[72px] shrink-0 text-right text-[12px] tabular-nums text-[var(--muted)]">{fmtNum(finishedCount(counts))} of {fmtNum(total)}</span>
    </span>
  );
}
