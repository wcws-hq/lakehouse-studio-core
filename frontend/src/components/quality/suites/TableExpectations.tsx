// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import Link from "next/link";
import { Plus, Sparkles } from "lucide-react";
import { Badge, Button, EmptyState } from "@/components/shell";
import { Notice, StatusBadge, pct, when } from "../shared";
import { RunNotes, RunResults, RunSummary } from "./RunResults";
import { SuggestDialog } from "./SuggestDialog";
import { SuiteActions } from "./SuiteActions";
import { SuiteEditor } from "./SuiteEditor";
import { SuiteTrend } from "./SuiteTrend";
import { useAccess } from "./access";
import { checksLabel, statusLabel, type Expectation, type Run, type Suite } from "./model";

export type TableExpectationRow = { suite_id: string; name: string; source: string; latest: Run | null };

/** Expectation suites of one table for the catalog Quality tab: latest run of each, run now, edit, suggest checks, trend and failing rows. */
export function TableExpectations({ fqn, suites, expectations, restricted, reload }: { fqn: string; suites: Suite[]; expectations: TableExpectationRow[]; restricted: boolean; reload: () => void }) {
  const { canWrite } = useAccess();
  const [creating, setCreating] = useState<{ table: string; expectations: Expectation[] } | null>(null);
  const [suggesting, setSuggesting] = useState(false);
  const byId = new Map(suites.map((s) => [s.id, s]));

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <div className="text-[var(--muted)]">Checks written with Great Expectations. They run when you ask, on a schedule, or as a job task.</div>
        <div className="flex-1" />
        <Button icon={<Sparkles />} disabled={!canWrite} onClick={() => setSuggesting(true)}>Suggest checks</Button>
        <Button variant="primary" icon={<Plus />} disabled={!canWrite} onClick={() => setCreating({ table: fqn, expectations: [] })}>New suite</Button>
      </div>
      {restricted && <Notice>A data policy restricts this table for you, so observed values from runs made by others are hidden.</Notice>}
      {expectations.length === 0 ? (
        <EmptyState compact title="No expectation suites on this table" description="Create a suite by hand, or let the profiler suggest checks from the data." />
      ) : expectations.map((row) => {
        const suite = byId.get(row.suite_id);
        if (!suite) return null;
        return (
          <section key={suite.id} className="flex flex-col gap-3 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4 shadow-[var(--shadow-card)]">
            <div className="flex flex-wrap items-start gap-3">
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <Link href={`/quality?suite=${suite.id}`} className="truncate text-[15px] font-semibold text-[var(--link)] hover:underline">{suite.name}</Link>
                  {row.latest ? <StatusBadge status={row.latest.status}>{statusLabel(row.latest.status)}</StatusBadge> : <Badge>Not run</Badge>}
                  {row.latest && <span className="text-[var(--muted)]">{pct(row.latest.pass_rate, 0)} passing</span>}
                </div>
                <div className="mt-0.5 text-[12px] text-[var(--muted)]">
                  {checksLabel(suite.expectations.length)}{suite.cron ? ` · ${suite.paused ? "schedule paused" : `scheduled ${suite.cron} ${suite.timezone}`}` : " · manual"} · owner {suite.owner}
                  {row.latest ? ` · last run ${when(row.latest.finished_at)}` : ""}
                </div>
              </div>
              <SuiteActions suite={suite} onChanged={reload} onDeleted={reload} />
            </div>
            {row.latest ? (
              <>
                <RunSummary run={row.latest} />
                <RunNotes run={row.latest} />
                <SuiteTrend key={row.latest.id} suiteId={suite.id} height={120} />
                <RunResults suite={suite} run={row.latest} />
              </>
            ) : <div className="text-[var(--muted)]">This suite has not run yet. Use Run now to see its results.</div>}
          </section>
        );
      })}
      {creating && <SuiteEditor prefill={creating} onClose={() => setCreating(null)} onSaved={() => { setCreating(null); reload(); }} />}
      {suggesting && <SuggestDialog table={fqn} onClose={() => setSuggesting(false)} onPick={(picked) => { setSuggesting(false); setCreating({ table: fqn, expectations: picked }); }} />}
    </div>
  );
}
