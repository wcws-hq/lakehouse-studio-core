// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Suspense, useEffect, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { CalendarClock, EyeOff, Fingerprint, GitCompareArrows, History, ScanSearch, ShieldAlert, SlidersHorizontal } from "lucide-react";
import { Badge, Button, EmptyState, Skeleton, Spinner, Table, type Column } from "@/components/shell";
import { Card, Notice, Stat, StatRow, StatRowSkeleton, TablePicker, useFetch, when } from "@/components/quality/shared";
import { usePiiAccess } from "@/components/quality/pii/access";
import MaskSuggestions from "@/components/quality/pii/MaskSuggestions";
import ScanResults from "@/components/quality/pii/ScanResults";
import ScanSettings from "@/components/quality/pii/ScanSettings";
import { ScanDiff, ScanHistory } from "@/components/quality/pii/ScanHistory";
import { qualityLink, type Options, type ScanDetail, type TableState } from "@/components/quality/pii/types";

type OverviewRow = { fqn: string; id: number | null; finished_at: number | null; classified: number; schedule: { cron: string; timezone: string; enabled: boolean; next_run_at: number | null } | null };

function Overview({ onOpen }: { onOpen: (fqn: string) => void }) {
  const q = useFetch<{ tables: OverviewRow[] }>("/api/pii/overview");
  const rows = q.data?.tables ?? [];
  const scanned = rows.filter((r) => r.id !== null);
  const columns: Column<OverviewRow>[] = [
    { key: "t", header: "Table", width: "40%", cell: (r) => <span className="mono">{r.fqn}</span> },
    { key: "c", header: "Classified columns", width: "20%", cell: (r) => (r.id === null ? <span className="text-[var(--muted)]">Not scanned</span> : <Badge tone={r.classified ? "warn" : "ok"} dot>{r.classified}</Badge>) },
    { key: "w", header: "Last scan", width: "20%", cell: (r) => (r.finished_at ? when(r.finished_at) : "Never") },
    { key: "s", header: "Rescan", cell: (r) => (r.schedule ? `${r.schedule.cron} (${r.schedule.timezone})${r.schedule.enabled ? "" : ", paused"}` : <span className="text-[var(--muted)]">Manual</span>) },
  ];
  return (
    <>
      {q.data ? rows.length > 0 && (
        <StatRow>
          <Stat label="Tables scanned" value={scanned.length} icon={<ScanSearch />} hue="blue" />
          <Stat label="With sensitive data" value={scanned.filter((r) => r.classified > 0).length} icon={<ShieldAlert />} hue="amber" tone="warn" />
          <Stat label="Classified columns" value={scanned.reduce((n, r) => n + r.classified, 0)} icon={<Fingerprint />} hue="rose" tone="err" />
          <Stat label="Rescanned on a schedule" value={rows.filter((r) => r.schedule?.enabled).length} icon={<CalendarClock />} hue="violet" />
        </StatRow>
      ) : !q.error && <StatRowSkeleton />}
      <Card title="Scanned tables" icon={<ScanSearch />} hue="blue" hint="Choose a table above to scan it, or open one of the tables scanned so far." flush>
        <Table columns={columns} rows={rows} rowKey={(r) => r.fqn} loading={!q.data && !q.error} error={q.error} onRowClick={(r) => onOpen(r.fqn)}
          empty={<EmptyState compact art="search" title="No table was scanned yet" description="Pick a table to look for emails, phone numbers, ID numbers and names in a sample of its text columns." />} />
      </Card>
    </>
  );
}

function TableScan({ table, opts }: { table: string; opts: Options | null }) {
  const { canWrite } = usePiiAccess();
  const state = useFetch<TableState>(`/api/pii/table?table=${encodeURIComponent(table)}`);
  const [viewId, setViewId] = useState<number | null>(null);
  const running = state.data?.running != null;
  const { reload } = state;
  useEffect(() => {
    if (!running) return;
    const id = setInterval(reload, 2000);
    return () => clearInterval(id);
  }, [running, reload]);

  const latest = state.data?.latest ?? null;
  const older = viewId !== null && latest?.id !== viewId ? viewId : null;
  const picked = useFetch<ScanDetail>(older === null ? null : `/api/pii/scans/${older}`);
  const shown = older === null ? latest : picked.data;

  return (
    <>
      <Card title="Scan settings" icon={<SlidersHorizontal />} hue="blue" hint="A scan samples rows of the table through the governed engine as you, so masks and row filters that apply to you apply to the sample. Only counts and confidences are stored, never the values.">
        {opts && state.data ? (
          <ScanSettings key={`${table}-${state.data.config?.fqn ?? "new"}`} table={table} opts={opts} config={state.data.config} busy={running} onScan={() => { setViewId(null); reload(); }} onSaved={reload} />
        ) : <Skeleton className="h-[140px] w-full" />}
      </Card>
      <Card title="Results" icon={<ScanSearch />} hue="amber" hint={shown ? <>Scan #{shown.id}, {when(shown.finished_at)}{shown.run_by ? `, run as ${shown.run_by}` : ""}.{older !== null ? " This is an older scan." : ""}</> : undefined}>
        {state.error ? <Notice tone="err">{state.error}</Notice>
          : !state.data ? <Skeleton className="h-[120px] w-full" />
          : running ? <div className="flex items-center gap-2 py-6 text-[var(--muted)]"><Spinner /> Scanning a sample of {table}. This takes a few seconds to a minute.</div>
          : shown ? <ScanResults key={shown.id} scan={shown} opts={opts} tags={state.data.tags} canApply={canWrite && older === null} onApplied={reload} />
          : <EmptyState compact art="search" title={state.data.last_error ? "The last scan failed" : "Not scanned yet"} description={state.data.last_error ?? "Choose the entity types and press Scan now."} />}
      </Card>
      {shown?.diff && !running && <Card title="Changes since the previous scan" icon={<GitCompareArrows />} hue="cyan"><ScanDiff diff={shown.diff} opts={opts} /></Card>}
      {shown && !running && (
        <Card title="Mask suggestions" icon={<EyeOff />} hue="violet" hint="Column masks hide the values from people a policy applies to. The suggestions follow the entity types found.">
          <MaskSuggestions scan={shown} opts={opts} />
        </Card>
      )}
      <Card title="Scan history" icon={<History />} hue="emerald" hint="Select a finished scan to look at its results." flush>
        <ScanHistory key={`${latest?.id ?? 0}-${running}`} table={table} selected={older ?? latest?.id ?? null} onSelect={setViewId} />
      </Card>
    </>
  );
}

function PiiPage() {
  const router = useRouter();
  const params = useSearchParams();
  const table = params.get("table") ?? "";
  const opts = useFetch<Options>("/api/pii/options");
  const open = (fqn: string) => router.push(fqn ? qualityLink("/quality/pii", fqn) : "/quality/pii");
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-3">
        <TablePicker value={table} onChange={open} placeholder="Choose a table to scan" />
        {table && <Button variant="link" onClick={() => open("")}>All scanned tables</Button>}
      </div>
      {table ? <TableScan key={table} table={table} opts={opts.data} /> : <Overview onOpen={open} />}
    </div>
  );
}

export default function Page() {
  return (
    <Suspense fallback={null}>
      <PiiPage />
    </Suspense>
  );
}
