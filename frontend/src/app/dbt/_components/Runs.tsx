// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { useHasPermission } from "@/components/auth/session";
import { EmptyState, Skeleton, cx } from "@/components/shell";
import { StatusBadge, fmtAgo, fmtDuration, useFetch } from "@/components/jobs/ui";
import { RunDetails, type RunView } from "./RunPanels";
import { runLabel, type DbtRun } from "./types";

export default function Runs({ runs, reload, selectedId, onSelect, onSelectResource }: {
  runs: DbtRun[] | null; reload: () => void; selectedId: number | null; onSelect: (id: number) => void; onSelectResource: (uid: string) => void;
}) {
  const [view, setView] = useState<RunView>("results");
  const picked = selectedId ?? runs?.[0]?.id ?? null;
  const listed = runs?.find((r) => r.id === picked) ?? null;
  const readable = useHasPermission("code.execute"); // one run's record is read with code.execute, the list is open
  const fallback = useFetch<DbtRun>(readable && picked !== null && runs && !listed ? `/api/dbt/runs/${picked}` : null);
  const current = listed ?? (fallback.data?.id === picked ? fallback.data : null);
  return (
    <div className="flex h-full min-h-0">
      <div className="w-[340px] shrink-0 overflow-auto border-r border-[var(--divider)]" aria-label="dbt runs">
        {!runs && Array.from({ length: 6 }, (_, i) => (
          <div key={i} className="space-y-2 border-b border-[var(--divider)] px-4 py-3"><Skeleton className="h-5 w-24" /><Skeleton className="h-3 w-full" /><Skeleton className="h-3 w-1/2" /></div>
        ))}
        {runs && !runs.length && <EmptyState compact art="list" title="No dbt runs yet" description="Choose Run on the Project tab to start one." />}
        {runs?.map((r) => (
          <button key={r.id} type="button" onClick={() => onSelect(r.id)} aria-current={r.id === picked}
            className={cx("block w-full border-b border-[var(--divider)] px-4 py-3 text-left transition-colors", r.id === picked ? "bg-[var(--selected)] shadow-[inset_2px_0_0_var(--accent)]" : "hover:bg-[var(--hover)]")}>
            <div className="mb-1 flex items-center gap-2">
              <StatusBadge status={r.status} />
              <span className="ml-auto text-[12px] text-[var(--muted)]">#{r.id} {fmtAgo(r.created_at)}</span>
            </div>
            <div className="mono truncate text-[12px]" title={runLabel(r)}>{runLabel(r)}</div>
            <div className="mt-0.5 text-[12px] text-[var(--muted)]">{r.origin === "job" ? "Job task" : "Manual"} · {fmtDuration(r.start_time && r.end_time ? r.end_time - r.start_time : null)}</div>
          </button>
        ))}
      </div>
      <div className="min-w-0 flex-1">
        {current
          ? <RunDetails key={current.id} initial={current} onChanged={reload} onSelectResource={onSelectResource} view={view} onView={setView} />
          : <EmptyState art="list" title={runs && !runs.length ? "Nothing has run yet" : "Select a run"} description="Pick a run to see its results, run events and logs." />}
      </div>
    </div>
  );
}
