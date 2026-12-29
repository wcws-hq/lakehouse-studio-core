// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { Suspense, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { CalendarClock, ChevronDown, CircleAlert, Database, History, Layers, Wrench } from "lucide-react";
import { Badge, Button, EmptyState, Menu, Select, StatusDot, Table, type BadgeTone, type Column } from "@/components/shell";
import { fmtBytes } from "@/components/catalog/api";
import { describeSchedule } from "@/components/jobs/cron";
import { Card, Notice, Stat, StatRow, StatRowSkeleton, useFetch } from "@/components/quality/shared";
import ConfirmVacuum from "@/components/quality/maintenance/ConfirmVacuum";
import PolicyDialog from "@/components/quality/maintenance/PolicyDialog";
import RunsTable from "@/components/quality/maintenance/RunsTable";
import { LABEL, OPERATIONS, ago, catalogHref, type Fleet, type FleetRow, type Run } from "@/components/quality/maintenance/api";
import { useRunNow } from "@/components/quality/maintenance/useRunNow";

const RUN_TONE: Record<string, BadgeTone> = { success: "ok", failed: "err", running: "info" };

function Schedules({ row }: { row: FleetRow }) {
  return (
    <div className="flex flex-col gap-0.5 text-[12px]">
      {OPERATIONS.map((op) => {
        const cfg = row.policy?.[op];
        return (
          <div key={op} className="flex gap-2 truncate">
            <span className="w-[74px] shrink-0 text-[var(--muted)]">{LABEL[op]}</span>
            <span className={cfg?.enabled ? "truncate" : "truncate text-[var(--muted)]"} title={cfg?.enabled ? cfg.cron : undefined}>
              {cfg?.enabled ? describeSchedule({ cron: cfg.cron, timezone: cfg.timezone, paused: false }) : "Off"}
            </span>
          </div>
        );
      })}
      {row.policy?.vacuum.enabled && (
        <div className="text-[var(--muted)]">VACUUM keeps {row.policy.vacuum.retention_hours} h, {row.vacuum.required ? (row.vacuum.unlocked ? "dry run passed" : "needs a dry run") : "no dry run first"}</div>
      )}
    </div>
  );
}

function LastRuns({ row }: { row: FleetRow }) {
  return (
    <div className="flex flex-col gap-0.5 text-[12px]">
      {OPERATIONS.map((op) => {
        const r = row.last[op];
        return (
          <div key={op} className="flex items-center gap-2" title={r?.error ?? undefined}>
            <span className="w-[74px] shrink-0 text-[var(--muted)]">{LABEL[op]}</span>
            {r ? <><StatusDot tone={RUN_TONE[r.status] ?? "neutral"} /><span>{r.status === "failed" ? "Failed" : ago(r.finished_at ?? r.started_at)}{r.dry_run ? " (dry run)" : ""}</span></> : <span className="text-[var(--muted)]">Never</span>}
          </div>
        );
      })}
    </div>
  );
}

function Maintenance() {
  const router = useRouter();
  const table = useSearchParams().get("table") ?? "";
  const fleet = useFetch<Fleet>("/api/maintenance/fleet", 10000);
  const runs = useFetch<Run[]>(`/api/maintenance/runs?limit=100${table ? "&table=" + encodeURIComponent(table) : ""}`, 10000);
  const [editing, setEditing] = useState<FleetRow | null>(null);
  const [confirming, setConfirming] = useState<FleetRow | null>(null);
  const refresh = () => { fleet.reload(); runs.reload(); };
  const { busy, run } = useRunNow(refresh);

  const all = fleet.data?.tables ?? [];
  const rows = table ? all.filter((r) => r.fqn === table) : all;
  const scheduled = all.filter((r) => r.policy && OPERATIONS.some((op) => r.policy?.[op].enabled)).length;
  const small = all.filter((r) => r.recommend_optimize).length;

  const columns: Column<FleetRow>[] = [
    { key: "table", header: "Table", width: "20%", cell: (r) => (
      <div className="flex flex-col">
        <Link href={catalogHref(r.fqn)} className="truncate text-[var(--link)] hover:underline" title={r.fqn}>{r.fqn}</Link>
        {r.engine !== "duckdb" && <span className="text-[12px] text-[var(--muted)]">Engine: {r.engine}</span>}
        {!r.delta && <span className="truncate text-[12px] text-[var(--err)]" title={r.error ?? undefined}>{r.error}</span>}
      </div>
    ) },
    { key: "files", header: "Files", width: "12%", cell: (r) => (r.delta ? (
      <div className="flex flex-col items-start gap-0.5">
        <span>{r.num_files} files, {fmtBytes(r.size_bytes)}</span>
        <span className="text-[12px] text-[var(--muted)]">avg {fmtBytes(r.avg_file_size)}</span>
        {r.recommend_optimize && <span title="Many small files: OPTIMIZE recommended"><Badge tone="warn">Small files</Badge></span>}
      </div>
    ) : "-") },
    { key: "schedule", header: "Schedule", width: "21%", cell: (r) => <Schedules row={r} /> },
    { key: "last", header: "Last runs", width: "13%", cell: (r) => <LastRuns row={r} /> },
    { key: "reclaim", header: "Reclaimable", width: "12%", className: "whitespace-normal", cell: (r) => (r.last_dry_run ? (
      <div className="flex flex-col">
        <span>{fmtBytes(r.last_dry_run.metrics.bytes ?? 0)}</span>
        <span className="text-[12px] text-[var(--muted)]">{r.last_dry_run.metrics.files ?? 0} files, dry run {ago(r.last_dry_run.finished_at)}</span>
      </div>
    ) : <span className="text-[12px] text-[var(--muted)]" title="Run a dry run to estimate what VACUUM could delete">Not estimated</span>) },
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "272px", align: "right", className: "sticky right-0 border-l border-[var(--divider)] bg-[var(--surface-1)]", cell: (r) => {
      const idle = busy === null && !r.running;
      return (
        <div className="flex items-center justify-end gap-2">
          <Button size="sm" onClick={() => setEditing(r)}>{r.policy ? "Edit" : "Schedule"}</Button>
          <Button size="sm" disabled={!r.delta || !idle} loading={busy === `${r.fqn}:vacuum:true`} onClick={() => run(r.fqn, r.engine, "vacuum", true)}>Dry run</Button>
          <Menu align="end" disabled={!r.delta || !idle} items={[
            { label: "Optimize", onSelect: () => run(r.fqn, r.engine, "optimize") },
            { label: "Vacuum", description: r.vacuum.unlocked ? "Deletes files" : "Needs a dry run first", disabled: !r.vacuum.unlocked, onSelect: () => setConfirming(r) },
            { label: "Checkpoint", onSelect: () => run(r.fqn, r.engine, "checkpoint") },
          ]} trigger={<Button size="sm" disabled={!r.delta || !idle} iconRight={<ChevronDown />}>Run now</Button>} />
        </div>
      );
    } },
  ];

  const failed = (runs.data ?? []).filter((r) => r.status === "failed").length;
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-3">
        <Select value={table} onChange={(v) => router.replace(v ? `/quality/maintenance?table=${encodeURIComponent(v)}` : "/quality/maintenance")} aria-label="Table" className="w-[320px]"
          options={[{ value: "", label: "All Delta tables" }, ...all.map((r) => ({ value: r.fqn, label: r.fqn })), ...(table && !all.some((r) => r.fqn === table) ? [{ value: table, label: table }] : [])]} />
      </div>
      {fleet.data ? all.length > 0 && (
        <StatRow>
          <Stat label="Delta tables" value={all.length} icon={<Database />} hue="blue" />
          <Stat label="With a schedule" value={scheduled} icon={<CalendarClock />} hue="emerald" />
          <Stat label="With many small files" value={small} icon={<Layers />} hue="amber" tone="warn" />
          <Stat label="Failed runs in the history" value={failed} icon={<CircleAlert />} hue="rose" tone="err" />
        </StatRow>
      ) : !fleet.error && <StatRowSkeleton />}
      <p className="text-[var(--muted)]">
        OPTIMIZE compacts small files, VACUUM deletes files no recent version needs (never inside the 7 day minimum retention, and only after a dry run of the same table), and checkpoints speed up
        opening large logs. Scheduled runs act as the policy owner.
      </p>

      <Card title="Delta tables" icon={<Wrench />} hue="blue" hint="Schedule maintenance, estimate what VACUUM could free, or run an operation now." flush>
        {fleet.error && !fleet.data ? <div className="px-4 pb-4"><Notice tone="err">{fleet.error}</Notice></div>
          : <Table columns={columns} rows={rows} rowKey={(r) => r.fqn} loading={!fleet.data} minWidth={1080}
              empty={<EmptyState compact art="data" title="No Delta tables" description={table ? `${table} is not a Delta table of this workspace.` : "Create a Delta table from the catalog or the SQL editor, then schedule its maintenance here."} />} />}
      </Card>

      <Card title="Run history" icon={<History />} hue="violet" hint="The last 100 runs, scheduled and manual." flush>
        <RunsTable runs={runs.data ?? []} loading={!runs.data && !runs.error} error={runs.error} onRetry={runs.reload} showTable={!table} empty={table ? `No maintenance runs for ${table} yet` : "No maintenance runs yet"} />
      </Card>

      {editing && <PolicyDialog fqn={editing.fqn} engine={editing.engine} onClose={() => setEditing(null)} onSaved={refresh} />}
      {confirming && <ConfirmVacuum fqn={confirming.fqn} retentionHours={confirming.policy?.vacuum.retention_hours ?? fleet.data?.limits.min_retention_hours ?? 168} onClose={() => setConfirming(null)} onConfirm={() => run(confirming.fqn, confirming.engine, "vacuum")} />}
    </div>
  );
}

export default function Page() {
  return <Suspense fallback={null}><Maintenance /></Suspense>;
}
