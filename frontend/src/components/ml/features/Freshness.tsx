// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { formatDate } from "@/components/workspace/ui";
import { Table, type Column } from "@/components/shell";

type Interval = { start: number; end: number };

const columns: Column<Interval>[] = [
  { key: "start", header: "Start", cell: (i) => formatDate(i.start) },
  { key: "end", header: "End", cell: (i) => formatDate(i.end) },
];

/** Materialized intervals drawn on a horizontal axis that ends at the current time, plus the exact bounds in a table. */
export function Freshness({ intervals }: { intervals: Interval[] }) {
  const [now] = useState(() => Date.now());
  if (intervals.length === 0) return <div className="text-[var(--muted)]">This view has not been materialized yet. Materialize it to serve online features.</div>;
  const min = Math.min(...intervals.map((i) => i.start));
  const max = Math.max(now, ...intervals.map((i) => i.end));
  const span = Math.max(1, max - min);
  const pct = (t: number) => ((t - min) / span) * 100;
  return (
    <div className="space-y-4">
      <div>
        <div className="relative h-7 rounded-md border border-[var(--line)] bg-[var(--surface-1)]">
          {intervals.map((i, k) => (
            <div key={k} title={`${formatDate(i.start)} to ${formatDate(i.end)}`} className="absolute top-0 h-full rounded-sm bg-[var(--accent-4)] opacity-80 shadow-[0_0_12px_-2px_var(--accent-4)]"
              style={{ left: `${pct(i.start)}%`, width: `${Math.max(0.5, pct(i.end) - pct(i.start))}%` }} />
          ))}
          <div className="absolute -top-1 h-9 w-0.5 rounded-full bg-[var(--accent-6)] shadow-[0_0_8px_var(--accent-6)]" style={{ left: `${pct(now)}%` }} title="Now" />
        </div>
        <div className="mt-1 flex justify-between text-[12px] text-[var(--muted)]"><span>{formatDate(min)}</span><span>Now</span></div>
      </div>
      <div className="overflow-hidden rounded-lg border border-[var(--line)]">
        <Table columns={columns} rows={intervals} rowKey={(i) => `${i.start}-${i.end}`} />
      </div>
    </div>
  );
}
