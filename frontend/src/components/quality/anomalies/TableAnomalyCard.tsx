// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { Activity } from "lucide-react";
import { Badge, Skeleton } from "@/components/shell";
import { fmtAgo } from "@/components/jobs/ui";
import { useFetch } from "../shared";
import { SEVERITY_ORDER, SEVERITY_TONE, type Monitor } from "./types";

/** Compact anomaly summary of one table for the catalog Quality tab: open anomalies, worst severity, last collection, link to the monitor page. */
export default function TableAnomalyCard({ fqn }: { fqn: string }) {
  const q = encodeURIComponent(fqn);
  const monitors = useFetch<Monitor[]>(`/api/anomalies/monitors?table=${q}`);
  const monitor = monitors.data?.[0];
  const open = monitor ? SEVERITY_ORDER.reduce((n, s) => n + (monitor.open[s] ?? 0), 0) : 0;
  const worst = monitor ? SEVERITY_ORDER.find((s) => monitor.open[s]) : undefined;
  return (
    <section className="rounded-lg border border-[var(--divider)] p-4" aria-label="Anomaly monitoring">
      <div className="mb-2 flex items-center gap-2 text-[13px] font-semibold"><Activity size={14} className="text-[var(--muted)]" />Anomaly monitoring</div>
      {monitors.error ? <div className="text-[13px] text-[var(--err)]">{monitors.error}</div> : !monitors.data ? <Skeleton className="h-10 w-full" /> : !monitor ? (
        <div className="text-[13px] text-[var(--muted)]">No monitor watches this table yet.</div>
      ) : (
        <div className="space-y-1.5 text-[13px]">
          <div className="flex flex-wrap items-center gap-2">
            {worst ? <Badge tone={SEVERITY_TONE[worst]}>{open} open, worst {worst}</Badge> : <Badge tone="ok">No open anomalies</Badge>}
            {!monitor.enabled && <Badge>Paused</Badge>}
          </div>
          <div className="text-[var(--muted)]">{monitor.metrics.length} metrics, last collected {monitor.last_run_at ? fmtAgo(monitor.last_run_at) : "never"}</div>
        </div>
      )}
      <Link href={`/quality/anomalies?table=${q}`} className="mt-3 inline-block text-[13px] text-[var(--accent-text)] hover:underline">
        {monitor ? "Open anomalies" : "Set up monitoring"}
      </Link>
    </section>
  );
}
