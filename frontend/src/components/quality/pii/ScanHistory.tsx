// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Badge, Table, type Column } from "@/components/shell";
import { StatusBadge, useFetch, when } from "../shared";
import { entityLabel, type Options, type ScanDetail, type ScanSummary } from "./types";

/** Past scans of a table; selecting one shows its results. Mount with a key that changes when a scan finishes to reload it. */
export function ScanHistory({ table, selected, onSelect }: { table: string; selected: number | null; onSelect: (id: number) => void }) {
  const q = useFetch<{ scans: ScanSummary[] }>(`/api/pii/scans?table=${encodeURIComponent(table)}`);
  const columns: Column<ScanSummary>[] = [
    { key: "id", header: "Scan", width: "70px", cell: (s) => `#${s.id}` },
    { key: "at", header: "Started", cell: (s) => when(s.started_at) },
    { key: "trigger", header: "Trigger", width: "110px", cell: (s) => (s.trigger === "schedule" ? "Schedule" : "Manual") },
    { key: "by", header: "Run as", width: "20%", cell: (s) => <span className="truncate">{s.run_by ?? "-"}</span> },
    { key: "status", header: "Status", width: "110px", cell: (s) => <StatusBadge status={s.status === "success" ? "passed" : s.status === "running" ? "running" : "failed"}>{s.status === "success" ? "Done" : s.status === "running" ? "Running" : "Failed"}</StatusBadge> },
    { key: "classified", header: "Classified columns", width: "150px", cell: (s) => (s.status === "success" ? s.classified : s.error ? <span className="text-[var(--err)]" title={s.error}>error</span> : "-") },
  ];
  return <Table columns={columns} rows={q.data?.scans ?? []} rowKey={(s) => String(s.id)} loading={!q.data && !q.error} error={q.error}
    onRowClick={(s) => { if (s.status === "success") onSelect(s.id); }} selectedKey={selected === null ? null : String(selected)} empty="No scans yet." />;
}

/** What changed against the previous scan of the table. */
export function ScanDiff({ diff, opts }: { diff: NonNullable<ScanDetail["diff"]>; opts: Options | null }) {
  if (diff.new.length === 0 && diff.gone.length === 0) return <div className="text-[var(--muted)]">No change against scan #{diff.previous_id}.</div>;
  return (
    <div className="flex flex-col gap-2">
      <div className="text-[var(--muted)]">Against scan #{diff.previous_id}:</div>
      {diff.new.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5"><span className="w-[120px] font-medium">Newly found</span>
          {diff.new.map((d) => <Badge key={`${d.column}-${d.entity}`} tone="warn">{d.column}: {entityLabel(opts, d.entity)}{d.new_column ? " (new column)" : ""}</Badge>)}</div>
      )}
      {diff.gone.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5"><span className="w-[120px] font-medium">Disappeared</span>
          {diff.gone.map((d) => <Badge key={`${d.column}-${d.entity}`} tone="ok">{d.column}: {entityLabel(opts, d.entity)}{d.gone_column ? " (column gone)" : ""}</Badge>)}</div>
      )}
    </div>
  );
}
