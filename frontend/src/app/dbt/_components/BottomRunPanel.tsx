// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { ChevronDown, ChevronUp, ExternalLink } from "lucide-react";
import { Button, EmptyState, IconButton, Select } from "@/components/shell";
import { fmtAgo, statusOf } from "@/components/jobs/ui";
import { RunDetails, type RunView } from "./RunPanels";
import { runLabel, type DbtRun } from "./types";

const MIN = 140;
const HEADER = 36;

/** Bottom panel of the Project tab: Results, Run events and Logs for one run, the latest by default. */
export default function BottomRunPanel({ runs, focusId, onFocus, open, onOpen, onViewAll, onSelectResource, onChanged }: {
  runs: DbtRun[] | null; focusId: number | null; onFocus: (id: number) => void; open: boolean; onOpen: (o: boolean) => void;
  onViewAll: () => void; onSelectResource: (uid: string) => void; onChanged: () => void;
}) {
  const [height, setHeight] = useState(300);
  const [view, setView] = useState<RunView>("results");
  const drag = useRef<{ y: number; h: number } | null>(null);
  const current = runs?.find((r) => r.id === focusId) ?? runs?.[0] ?? null;

  return (
    <section aria-label="Run output" className="relative flex shrink-0 flex-col border-t border-[var(--divider)] bg-[var(--bg)]" style={{ height: open ? height : HEADER }}>
      {open && (
        <div role="separator" aria-orientation="horizontal" aria-label="Resize the run output" className="absolute inset-x-0 -top-1 z-20 h-2 cursor-row-resize touch-none hover:bg-[var(--selected)]"
          onPointerDown={(e) => { e.currentTarget.setPointerCapture(e.pointerId); drag.current = { y: e.clientY, h: height }; }}
          onPointerMove={(e) => { if (drag.current) setHeight(Math.max(MIN, Math.min(window.innerHeight * 0.75, drag.current.h + drag.current.y - e.clientY))); }}
          onPointerUp={() => { drag.current = null; }} />
      )}
      <div className="flex h-9 shrink-0 items-center gap-3 px-3">
        <span className="font-semibold">Run output</span>
        {runs && runs.length > 0 && (
          <Select<string> className="min-w-[300px]" value={current ? String(current.id) : null} onChange={(v) => { onFocus(Number(v)); onOpen(true); }} aria-label="Run"
            options={runs.slice(0, 25).map((r) => ({ value: String(r.id), label: `#${r.id} ${runLabel(r)} · ${statusOf(r.status).label} · ${fmtAgo(r.created_at)}` }))} />
        )}
        <div className="ml-auto flex items-center gap-1">
          <Button size="sm" variant="ghost" iconRight={<ExternalLink />} onClick={onViewAll}>All runs</Button>
          <IconButton size="sm" label={open ? "Collapse run output" : "Expand run output"} icon={open ? <ChevronDown /> : <ChevronUp />} onClick={() => onOpen(!open)} />
        </div>
      </div>
      {open && (
        <div className="min-h-0 flex-1 border-t border-[var(--divider)]">
          {runs === null ? null : current
            ? <RunDetails key={current.id} initial={current} onChanged={onChanged} onSelectResource={onSelectResource} view={view} onView={setView} compact />
            : <EmptyState compact title="No dbt runs yet" description="Choose Run to build the project, or Run selected for the resource you have open. Results, run events and logs appear here." />}
        </div>
      )}
    </section>
  );
}
