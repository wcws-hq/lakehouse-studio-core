// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { History } from "lucide-react";
import { fmtBytes, Pager } from "@/components/admin/ui";
import { Badge, EmptyState, Table, type BadgeTone, type Column } from "@/components/shell";
import FetchNotice from "../FetchNotice";
import { Panel } from "@/components/compute/ui";
import { lasted, utcText } from "./format";
import type { BackupRun, Page } from "./types";

const STATUS: Record<BackupRun["status"], { tone: BadgeTone; label: string }> = { running: { tone: "info", label: "Running" }, ok: { tone: "ok", label: "Finished" }, failed: { tone: "err", label: "Failed" } };
const TYPE_LABEL: Record<BackupRun["type"], string> = { full: "Full", diff: "Differential", incr: "Incremental" };
const TRIGGER_LABEL: Record<BackupRun["trigger"], string> = { manual: "Manual", scheduled: "Scheduled", "pre-restore": "Before a restore" };

/** Every backup run of the instance, newest first, one server page at a time. */
export default function HistoryPanel({ page, error, onRetry, offset, size, onOffset, onSize }:
  { page: Page<BackupRun> | null; error: string | null; onRetry: () => void; offset: number; size: number; onOffset: (n: number) => void; onSize: (n: number) => void }) {
  const columns: Column<BackupRun>[] = [
    { key: "started", header: "Started", width: "17%", cell: (r) => <span className="tnum">{utcText(r.started_at)}</span> },
    { key: "type", header: "Type", width: "12%", cell: (r) => TYPE_LABEL[r.type] },
    { key: "trigger", header: "Started by", width: "14%", cell: (r) => <span title={r.actor}>{TRIGGER_LABEL[r.trigger]}</span> },
    { key: "status", header: "Status", width: "11%", cell: (r) => <Badge tone={STATUS[r.status].tone} dot>{STATUS[r.status].label}</Badge> },
    { key: "duration", header: "Took", width: "9%", cell: (r) => <span className="tnum">{lasted(r.status === "running" ? null : r.duration_seconds)}</span> },
    { key: "size", header: "Size", width: "9%", cell: (r) => <span className="tnum">{r.size_bytes == null ? "None" : fmtBytes(r.size_bytes)}</span> },
    { key: "label", header: "Backup", width: "14%", cell: (r) => r.label ? <span className="mono text-[12px]">{r.label}</span> : <span className="text-[var(--muted)]">None</span> },
    { key: "error", header: "Result", cell: (r) => r.error
      ? <span className="block truncate text-[12px] text-[var(--err)]" title={r.error}>{r.error}{r.attempts > 1 ? ` (${r.attempts} attempts)` : ""}</span>
      : <span className="text-[12px] text-[var(--muted)]">{r.attempts > 1 ? `Worked on attempt ${r.attempts}` : ""}</span> },
  ];
  const total = page?.total ?? 0;
  return (
    <Panel title="Backup history" description="Manual, scheduled and safety backups" bodyClassName="p-0">
      {error && <div className="p-4"><FetchNotice error={error} stale={page != null} what="the backup history" onRetry={onRetry} /></div>}
      {!(error && !page) && (
        <Table columns={columns} rows={page?.items ?? []} rowKey={(r) => String(r.id)} loading={!page} minWidth={1000}
          empty={<EmptyState compact icon={<History />} title="No backups yet" description="Run a backup or set a schedule. Every run is listed here." />} />
      )}
      {page && total > 0 && (
        <div className="px-4">
          <Pager page={Math.floor(offset / size)} pages={Math.ceil(total / size)} onPage={(p) => onOffset(p * size)} total={total} label="backups" pageSize={size}
            onPageSize={(n) => { onSize(n); onOffset(0); }} />
        </div>
      )}
    </Panel>
  );
}
