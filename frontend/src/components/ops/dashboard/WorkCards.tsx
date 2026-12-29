// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { HardDrive, ListChecks, Warehouse } from "lucide-react";
import type { ReactNode } from "react";
import { Badge, EmptyState, StatusDot, Table, type BadgeTone, type Column } from "@/components/shell";
import { fmtBytes } from "@/components/admin/ui";
import type { Disk, Overview } from "./types";
import { Card, Fact, Muted, NO_DATA } from "./ui";

/** A count that fades when it is zero, so the rows that need a look stand out. */
function Count({ n }: { n: number }) {
  return <span className={n === 0 ? "text-[var(--faint)]" : "font-semibold"}>{n.toLocaleString()}</span>;
}

export function QueuesCard({ queues, loading }: { queues: Overview["queues"] | null; loading: boolean }) {
  const q = queues;
  return (
    <Card title="Queues and workers" note="Work waiting for or running on this server." icon={<ListChecks />} hue="amber" loading={loading || !q}>
      {q && (
        <div className="text-[13px]">
          <Fact label="Job runs queued"><Count n={q.jobs_queued} /></Fact>
          <Fact label="Job runs running"><Count n={q.jobs_running} /></Fact>
          <Fact label="Statements running"><Count n={q.queries_running} /></Fact>
          <Fact label="Notifications queued"><Count n={q.notifications_queued} /></Fact>
          <Fact label="Webhook deliveries pending"><Count n={q.webhook_pending} /></Fact>
          <Fact label="Webhook deliveries retrying"><Count n={q.webhook_retrying} /></Fact>
          <Fact label="Webhook dead letters">
            {q.webhook_dead > 0
              ? <span className="inline-flex items-center gap-2"><Badge tone="err">{q.webhook_dead.toLocaleString()}</Badge><Link href="/settings/webhooks" className="text-[var(--link)] hover:underline">Review</Link></span>
              : <Count n={0} />}
          </Fact>
        </div>
      )}
    </Card>
  );
}

const WAREHOUSE_TONE: Record<string, BadgeTone> = { running: "ok", starting: "info", stopped: "neutral", stopping: "neutral", failed: "err", error: "err" };

export function WarehousesCard({ warehouses, loading }: { warehouses: Overview["warehouses"] | null; loading: boolean }) {
  const total = warehouses?.reduce((n, w) => n + w.count, 0) ?? 0;
  return (
    <Card title="Warehouses" note="SQL warehouses by state." icon={<Warehouse />} hue="cyan" loading={loading}>
      {total === 0 ? <EmptyState compact art="data" title="No warehouses yet" description="SQL warehouses you create show up here by state." className="!py-3" /> : (
        <div className="text-[13px]">
          {warehouses?.map((w) => (
            <Fact key={w.state} label={w.state.charAt(0).toUpperCase() + w.state.slice(1).toLowerCase()}>
              <span className="inline-flex items-center gap-2"><StatusDot tone={WAREHOUSE_TONE[w.state.toLowerCase()] ?? "neutral"} /><span className="font-semibold">{w.count}</span></span>
            </Fact>
          ))}
        </div>
      )}
    </Card>
  );
}

const STORE_COLUMNS: Column<Disk["sqlite"][number]>[] = [
  { key: "name", header: "Store", cell: (s) => <span className="block truncate font-mono text-[12px]" title={s.name}>{s.name}</span> },
  { key: "bytes", header: "Size", width: "100px", align: "right", cell: (s) => fmtBytes(s.bytes) },
];

function Stat({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="min-w-0 rounded-lg border border-[var(--divider)] bg-[var(--surface-2)] px-3 py-2">
      <div className="truncate text-[12px] text-[var(--muted)]">{label}</div>
      <div className="mt-0.5 truncate text-[15px] font-semibold tabular-nums">{children}</div>
    </div>
  );
}

export function DiskCard({ disk, loading }: { disk: Disk | null; loading: boolean }) {
  const freePercent = disk?.free_percent ?? null;
  const used = freePercent === null ? 0 : Math.min(100, Math.max(0, 100 - freePercent));
  const tone = freePercent === null ? "var(--accent)" : freePercent < 10 ? "var(--err)" : freePercent < 20 ? "var(--warn)" : "var(--accent-4)";
  return (
    <Card title="Disk usage" note={disk ? <span className="break-all">{disk.path}</span> : undefined} icon={<HardDrive />} hue="emerald" loading={loading || !disk}>
      {disk && (
        <div className="grid items-start gap-5 lg:grid-cols-2">
          <div className="min-w-0">
            <div className="flex items-baseline justify-between gap-3">
              <span className="text-[13px]"><span className="text-[22px] font-semibold tracking-[-0.02em] tabular-nums">{fmtBytes(disk.free_bytes)}</span> <span className="text-[var(--muted)]">free of {fmtBytes(disk.total_bytes)}</span></span>
              <span className="text-[12px] tabular-nums text-[var(--muted)]">{freePercent === null ? NO_DATA : `${freePercent.toFixed(1)}% free`}</span>
            </div>
            <div className="mt-2.5 h-2 overflow-hidden rounded-full bg-[var(--tag-bg)]" role="progressbar" aria-label="Disk used" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(used)}>
              <div className="h-full rounded-full transition-[width] duration-500" style={{ width: `${used}%`, background: tone, boxShadow: `0 0 12px -2px ${tone}` }} />
            </div>
            <div className="mt-4 grid gap-2 sm:grid-cols-3">
              <Stat label="Workspace data">{disk.data_root_bytes === null ? NO_DATA : fmtBytes(disk.data_root_bytes)}</Stat>
              <Stat label="Warehouse file">{disk.warehouse_bytes === null ? NO_DATA : fmtBytes(disk.warehouse_bytes)}</Stat>
              <Stat label="All SQLite stores">{fmtBytes(disk.sqlite_total_bytes)}</Stat>
            </div>
          </div>
          <div className="min-w-0">
            <div className="mb-1 text-[12px] font-semibold text-[var(--muted)]">Largest SQLite stores</div>
            <Table columns={STORE_COLUMNS} rows={disk.sqlite} rowKey={(s) => s.name} density="dense" maxHeight={212} empty={<Muted>No SQLite stores.</Muted>} />
          </div>
        </div>
      )}
    </Card>
  );
}
