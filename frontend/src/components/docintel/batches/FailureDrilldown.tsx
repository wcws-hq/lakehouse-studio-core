// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import Link from "next/link";
import { ChevronDown, ChevronRight, TriangleAlert } from "lucide-react";
import { Badge } from "@/components/shell";
import type { VizSpec } from "@/components/charts";
import { ChartCard } from "../ChartCard";
import { projectHref } from "../ProjectShell";
import { Card, LoadError, Notice, PaneSkeleton, fmtNum } from "../ui";
import type { BatchItem, Page } from "../types";
import { DocLink } from "../evaluation/DocLink";

const SHOWN_PER_GROUP = 50;
const UNKNOWN_CODE = "unknown";

type Group = { code: string; items: BatchItem[]; retryable: boolean | null; message: string };

/** Failed items grouped by the error code they ended with, largest group first. */
function groupFailures(items: BatchItem[]): Group[] {
  const by = new Map<string, BatchItem[]>();
  for (const it of items) {
    const code = it.error?.code || UNKNOWN_CODE;
    by.set(code, [...(by.get(code) ?? []), it]);
  }
  return [...by.entries()].map(([code, list]) => {
    const flags = list.map((i) => i.error?.retryable).filter((r): r is boolean => typeof r === "boolean");
    return { code, items: list, retryable: flags.length === 0 ? null : flags.some(Boolean), message: list.find((i) => i.error?.message)?.error?.message ?? "" };
  }).sort((a, b) => b.items.length - a.items.length);
}

function ItemList({ group, projectId }: { group: Group; projectId: string }) {
  const shown = group.items.slice(0, SHOWN_PER_GROUP);
  return (
    <div className="border-t border-[var(--divider)] bg-[var(--surface-1)] px-3 py-2">
      <ul className="flex flex-col divide-y divide-[var(--divider)]">
        {shown.map((it) => (
          <li key={it.id} className="grid gap-x-4 gap-y-0.5 py-1.5 md:grid-cols-[minmax(0,2fr)_minmax(0,3fr)_auto]">
            <span className="truncate font-mono text-[12px]" title={it.ref}>{it.ref}</span>
            <span className="truncate text-[12px] text-[var(--muted)]" title={it.error?.message}>{it.error?.message || "No message"} ({it.attempts} attempt{it.attempts === 1 ? "" : "s"})</span>
            <span className="flex items-center gap-3 text-[12px]">
              {it.document_id ? <DocLink projectId={projectId} documentId={it.document_id} className="max-w-[200px] truncate text-[var(--accent-text)] hover:underline" /> : <span className="text-[var(--faint)]">No document</span>}
              {it.document_id && it.run_id && <Link href={`${projectHref(projectId, "documents", it.document_id)}?run=${encodeURIComponent(it.run_id)}`} className="text-[var(--accent-text)] hover:underline">Run</Link>}
            </span>
          </li>
        ))}
      </ul>
      {group.items.length > shown.length && <div className="pt-2 text-[12px] text-[var(--muted)]">Showing {shown.length} of {fmtNum(group.items.length)} failed items with this error. Filter the item table below by Failed to page through all of them.</div>}
    </div>
  );
}

/** Why items failed: a bar chart of the error codes and, per code, the items (open a group to see them). */
export function FailureDrilldown({ failed, projectId, failedTotal, error, onRetry }: { failed: Page<BatchItem> | null; projectId: string; failedTotal: number; error: string | null; onRetry: () => void }) {
  const [open, setOpen] = useState<string | null>(null);
  const groups = useMemo(() => groupFailures(failed?.items ?? []), [failed]);
  const spec = useMemo<VizSpec | null>(() => (groups.length === 0 ? null : {
    type: "cartesian", categories: groups.map((g) => g.code), stack: "none", horizontal: true, legend: "hidden", labels: true,
    series: [{ name: "Failed items", kind: "bar", values: groups.map((g) => g.items.length) }], y: { title: "Failed items", integer: true },
  }), [groups]);
  const loaded = failed?.items.length ?? 0;

  return (
    <div className="flex flex-col gap-4">
      {error ? <Card title="Failures"><LoadError compact title="The failed items could not be loaded" message={error} onRetry={onRetry} /></Card>
        : !failed ? <Card title="Failures"><PaneSkeleton rows={4} /></Card>
        : (
          <div className="grid gap-4 xl:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
            <ChartCard title="Failures by error" hint={`${fmtNum(failedTotal)} failed item${failedTotal === 1 ? "" : "s"} in ${groups.length} group${groups.length === 1 ? "" : "s"}.`} icon={<TriangleAlert />} hue="rose" spec={spec}
              height={Math.max(180, groups.length * 34 + 60)} empty="No failed items." />
            <Card flush title="Error groups" hint="Open a group to see its items and the message each failed with.">
              <ul className="flex flex-col">
                {groups.map((g) => {
                  const expanded = open === g.code;
                  return (
                    <li key={g.code} className="border-t border-[var(--divider)] first:border-t-0">
                      <button type="button" aria-expanded={expanded} onClick={() => setOpen(expanded ? null : g.code)}
                        className="flex w-full cursor-pointer items-center gap-2 px-4 py-2 text-left hover:bg-[var(--hover)]">
                        {expanded ? <ChevronDown size={16} aria-hidden className="shrink-0 text-[var(--muted)]" /> : <ChevronRight size={16} aria-hidden className="shrink-0 text-[var(--muted)]" />}
                        <span className="min-w-0 flex-1">
                          <span className="block truncate font-mono text-[12px] font-medium">{g.code}</span>
                          <span className="block truncate text-[12px] text-[var(--muted)]">{g.message || "No message recorded"}</span>
                        </span>
                        {g.retryable !== null && <Badge tone={g.retryable ? "info" : "neutral"}>{g.retryable ? "Retryable" : "Not retryable"}</Badge>}
                        <Badge tone="err">{fmtNum(g.items.length)}</Badge>
                      </button>
                      {expanded && <ItemList group={g} projectId={projectId} />}
                    </li>
                  );
                })}
              </ul>
            </Card>
          </div>
        )}
      {failed && failedTotal > loaded && <Notice tone="info">The groups are built from the first {fmtNum(loaded)} of {fmtNum(failedTotal)} failed items.</Notice>}
    </div>
  );
}
