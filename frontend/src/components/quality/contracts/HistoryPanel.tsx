// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { GitCompareArrows, History, Tags } from "lucide-react";
import { Badge, EmptyState, Select, Skeleton, Table, type Column } from "@/components/shell";
import { Card, Notice, StatusBadge, useFetch, when } from "../shared";
import { BUMP_TONE, show, type CheckRow, type VersionChange, type VersionRow } from "./types";

type Diff = { from: string; to: string; bump: "major" | "minor" | "patch" | null; changes: VersionChange[] };

function ChangeList({ changes }: { changes: VersionChange[] }) {
  if (changes.length === 0) return <div className="text-[var(--muted)]">No differences.</div>;
  return (
    <ul className="flex flex-col gap-1">
      {changes.map((c, i) => (
        <li key={i} className="flex items-center gap-2"><Badge tone={BUMP_TONE[c.severity]}>{c.severity}</Badge><span>{c.detail}</span></li>
      ))}
    </ul>
  );
}

function DiffView({ id, from, to }: { id: number; from: string; to: string }) {
  const diff = useFetch<Diff>(from && to && from !== to ? `/api/contracts/${id}/diff?from=${encodeURIComponent(from)}&to=${encodeURIComponent(to)}` : null);
  if (from === to) return <div className="text-[var(--muted)]">Pick two different versions to compare.</div>;
  if (diff.error) return <Notice tone="err">{diff.error}</Notice>;
  if (!diff.data) return <Skeleton className="h-10 w-full" />;
  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center gap-2">
        <span>From v{diff.data.from} to v{diff.data.to}</span>
        {diff.data.bump && <Badge tone={BUMP_TONE[diff.data.bump]}>{diff.data.bump} change</Badge>}
      </div>
      <ChangeList changes={diff.data.changes} />
    </div>
  );
}

/** Version history of the contract with a diff between any two versions, and the history of check results. Mount it with a `key` that changes after a save or a check to reload. */
export default function HistoryPanel({ id }: { id: number }) {
  const versions = useFetch<{ versions: VersionRow[] }>(`/api/contracts/${id}/versions`);
  const checks = useFetch<{ checks: CheckRow[] }>(`/api/contracts/${id}/checks`);
  const rows = versions.data?.versions ?? [];
  const [pick, setPick] = useState<{ from: string; to: string } | null>(null);
  const from = pick?.from ?? rows[1]?.version ?? "";
  const to = pick?.to ?? rows[0]?.version ?? "";
  const options = rows.map((r) => ({ value: r.version, label: `v${r.version}` }));

  const vcols: Column<VersionRow>[] = [
    { key: "version", header: "Version", width: "100px", cell: (r) => <span className="mono">v{r.version}</span> },
    { key: "bump", header: "Change", width: "100px", cell: (r) => <Badge tone={BUMP_TONE[r.bump]}>{r.bump}</Badge> },
    { key: "summary", header: "What changed", className: "whitespace-normal", cell: (r) => <><ChangeList changes={r.changes} />{r.note && <div className="mt-1 text-[var(--muted)]">{r.note}</div>}</> },
    { key: "author", header: "Author", width: "200px", cell: (r) => r.author },
    { key: "when", header: "When", width: "200px", cell: (r) => when(r.created_at) },
  ];
  const ccols: Column<CheckRow>[] = [
    { key: "when", header: "Checked", width: "190px", cell: (r) => when(r.checked_at) },
    { key: "status", header: "Result", width: "130px", cell: (r) => <StatusBadge status={r.status} /> },
    { key: "version", header: "Contract", width: "100px", cell: (r) => <span className="mono">v{r.version}</span> },
    { key: "by", header: "Run by", width: "240px", cell: (r) => (r.trigger === "scheduled" ? "Schedule" : `${r.actor ?? "?"} (${r.trigger})`) },
    { key: "violations", header: "Violations", className: "whitespace-normal", cell: (r) => (r.violations.length === 0 ? <span className="text-[var(--muted)]">None</span>
      : <span>{r.violations.slice(0, 4).map((v) => `${v.kind}${v.column ? ` ${v.column}` : ""}: ${show(v.actual)}`).join("; ")}{r.violations.length > 4 ? ` and ${r.violations.length - 4} more` : ""}</span>) },
  ];
  return (
    <div className="flex flex-col gap-4">
      <Card title="Versions" hint="Every saved change to the contract and how big it was." icon={<Tags />} hue="violet" flush>
        <Table columns={vcols} rows={rows} rowKey={(r) => r.version} loading={!versions.data && !versions.error} error={versions.error ? <span className="text-[var(--err)]">{versions.error}</span> : undefined} />
      </Card>
      {rows.length > 1 && (
        <Card title="Compare versions" icon={<GitCompareArrows />} hue="blue">
          <div className="mb-3 flex items-center gap-2">
            <Select aria-label="From version" className="w-[120px]" value={from} options={options} onChange={(v) => setPick({ from: v, to })} />
            <span className="text-[var(--muted)]">to</span>
            <Select aria-label="To version" className="w-[120px]" value={to} options={options} onChange={(v) => setPick({ from, to: v })} />
          </div>
          <DiffView id={id} from={from} to={to} />
        </Card>
      )}
      <Card title="Check history" hint="Results of the scheduled, manual and CI checks." icon={<History />} hue="cyan" flush>
        <Table columns={ccols} rows={checks.data?.checks ?? []} rowKey={(r) => String(r.id)} loading={!checks.data && !checks.error}
          error={checks.error ? <span className="text-[var(--err)]">{checks.error}</span> : undefined}
          empty={<EmptyState compact art="list" title="No checks have run yet" />} />
      </Card>
    </div>
  );
}
