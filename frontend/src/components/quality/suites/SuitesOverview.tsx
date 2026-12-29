// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { CircleAlert, CircleCheck, CircleDashed, Database, Plus, Sparkles, TriangleAlert } from "lucide-react";
import { Badge, Button, EmptyState, Table, type Column } from "@/components/shell";
import { Card, StatusBadge, Stat, StatRow, StatRowSkeleton, TablePicker, pct, useFetch, whenShort } from "../shared";
import { SuggestDialog } from "./SuggestDialog";
import { SuiteDetail } from "./SuiteDetail";
import { SuiteEditor } from "./SuiteEditor";
import { TableTrends } from "./TableTrends";
import { useAccess } from "./access";
import { checksLabel, statusLabel, type Expectation, type Suite } from "./model";

type TableRow = { table: string; engine: string; suites: number; evaluated: number; failed: number; error_failed: number; last_run_at: number | null; scheduled: boolean; status: string; pass_rate: number | null };
type Summary = { totals: { tables: number; suites: number; passing: number; warning: number; failing: number; not_run: number }; tables: TableRow[] };

function scheduleText(s: Suite): string {
  if (!s.cron) return "Manual";
  return s.paused ? `${s.cron} (paused)` : s.cron;
}

/** The Checks tab of /quality: every suite with its latest status, or one suite in detail (`?suite=<id>`), optionally for one table (`?table=<fqn>`). */
export function SuitesOverview() {
  const params = useSearchParams();
  const router = useRouter();
  const { canWrite } = useAccess();
  const table = params.get("table") ?? "";
  const suiteId = params.get("suite");
  const q = table ? `?table=${encodeURIComponent(table)}` : "";
  const suites = useFetch<{ suites: Suite[] }>(`/api/quality/suites${q}`);
  const summary = useFetch<Summary>(`/api/quality/summary${q}`);
  const [creating, setCreating] = useState<{ table: string; expectations: Expectation[] } | "blank" | null>(null);
  const [suggesting, setSuggesting] = useState(false);

  /** Opening a suite or drilling into a table adds a history entry so Back returns to where you were; the table picker only replaces it. */
  const go = (next: Record<string, string>, mode: "push" | "replace" = "replace") => {
    const sp = new URLSearchParams(params.toString());
    for (const [k, v] of Object.entries(next)) { if (v) sp.set(k, v); else sp.delete(k); }
    const text = sp.toString();
    router[mode](text ? `/quality?${text}` : "/quality");
  };
  const reload = () => { suites.reload(); summary.reload(); };

  if (suiteId) {
    return <SuiteDetail id={suiteId} onBack={() => go({ suite: "" }, "push")} onDeleted={() => { go({ suite: "" }); reload(); }} />;
  }

  const rows = suites.data?.suites ?? [];
  const suiteColumns: Column<Suite>[] = [
    { key: "name", header: "Suite", cell: (s) => <><div className="truncate font-medium" title={s.name}>{s.name}</div><div className="truncate text-[12px] text-[var(--muted)]" title={s.owner}>{checksLabel(s.expectations.length)}, {s.owner}</div></> },
    { key: "table", header: "Table", width: "28%", cell: (s) => <span className="mono truncate" title={s.table_fqn}>{s.table_fqn}</span> },
    { key: "status", header: "Status", width: "112px", cell: (s) => (s.latest ? <StatusBadge status={s.latest.status}>{statusLabel(s.latest.status)}</StatusBadge> : <Badge>Not run</Badge>) },
    { key: "rate", header: "Pass rate", width: "84px", cell: (s) => pct(s.latest?.pass_rate, 0) },
    { key: "last", header: "Last run", width: "132px", cell: (s) => (s.latest ? whenShort(s.latest.finished_at) : "Never") },
    { key: "schedule", header: "Schedule", width: "124px", cell: (s) => <span className="mono truncate text-[12px]" title={scheduleText(s)}>{scheduleText(s)}</span> },
  ];
  const tableColumns: Column<TableRow>[] = [
    { key: "table", header: "Table", width: "36%", cell: (t) => <span className="mono truncate" title={t.table}>{t.table}</span> },
    { key: "suites", header: "Suites", width: "72px", cell: (t) => t.suites },
    { key: "status", header: "Status", width: "112px", cell: (t) => <StatusBadge status={t.status === "not run" ? "none" : t.status}>{statusLabel(t.status)}</StatusBadge> },
    { key: "rate", header: "Pass rate", width: "84px", cell: (t) => pct(t.pass_rate, 0) },
    { key: "failing", header: "Failing checks", width: "124px", cell: (t) => t.failed },
    { key: "last", header: "Last run", cell: (t) => (t.last_run_at ? whenShort(t.last_run_at) : "Never") },
  ];
  const t = summary.data?.totals;

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-wrap items-center gap-2">
        <TablePicker value={table} onChange={(v) => go({ table: v })} allowAll />
        <div className="flex-1" />
        <Button icon={<Sparkles />} disabled={!canWrite || !table} onClick={() => setSuggesting(true)}>Suggest checks</Button>
        <Button variant="primary" icon={<Plus />} disabled={!canWrite} onClick={() => setCreating("blank")}>New suite</Button>
      </div>
      {!canWrite && <div className="text-[12px] text-[var(--muted)]">Your role can read quality results but not change suites.</div>}
      {!table && !(suites.data && rows.length === 0 && !suites.error) && (t ? (
        <StatRow>
          <Stat label="Tables checked" value={t.tables} icon={<Database />} hue="blue" />
          <Stat label="Passing" value={t.passing} icon={<CircleCheck />} hue="emerald" tone="ok" />
          <Stat label="With warnings" value={t.warning} icon={<TriangleAlert />} hue="amber" tone="warn" />
          <Stat label="Failing" value={t.failing} icon={<CircleAlert />} hue="rose" tone="err" />
          <Stat label="Not run yet" value={t.not_run} icon={<CircleDashed />} hue="violet" />
        </StatRow>
      ) : !summary.error && <StatRowSkeleton count={5} />)}

      {suites.error ? <EmptyState title="Suites could not be loaded" description={suites.error} />
        : suites.data && rows.length === 0 ? (
          <EmptyState art="list" title={table ? "No suites on this table yet" : "No expectation suites yet"}
            description="A suite is a set of checks on a table: no nulls, unique ids, values in range, fresh data, custom SQL. Create one to start tracking quality."
            action={canWrite ? <Button variant="primary" icon={<Plus />} onClick={() => setCreating({ table, expectations: [] })}>New suite</Button> : undefined} />
        ) : (
          <>
            {table && (
              <Card title="Pass rate, last 30 days" hint="Share of checks that passed in each run of the suites on this table.">
                <TableTrends table={table} />
              </Card>
            )}
            {!table && (summary.data ? summary.data.tables.length > 0 && (
              <Card title="Tables" hint="Worst status of the suites on each table. Select one to filter the page." flush>
                <Table columns={tableColumns} rows={summary.data.tables} rowKey={(r) => r.table} onRowClick={(r) => go({ table: r.table }, "push")} density="dense" />
              </Card>
            ) : !summary.error && (
              <Card title="Tables" hint="Worst status of the suites on each table. Select one to filter the page." flush>
                <Table columns={tableColumns} rows={[]} rowKey={(r) => r.table} density="dense" loading />
              </Card>
            ))}
            <Card title="Suites" hint="Select a suite to see its latest results, trend and run history." flush>
              <Table columns={suiteColumns} rows={rows} rowKey={(s) => s.id} onRowClick={(s) => go({ suite: s.id }, "push")} loading={!suites.data} />
            </Card>
          </>
        )}

      {creating && (
        <SuiteEditor prefill={creating === "blank" ? { table, expectations: [] } : creating} onClose={() => setCreating(null)}
          onSaved={(s) => { setCreating(null); reload(); go({ suite: s.id }, "push"); }} />
      )}
      {suggesting && table && (
        <SuggestDialog table={table} onClose={() => setSuggesting(false)} onPick={(picked) => { setSuggesting(false); setCreating({ table, expectations: picked }); }} />
      )}
    </div>
  );
}
