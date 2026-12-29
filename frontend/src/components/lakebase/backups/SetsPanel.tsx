// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Archive, ClipboardCheck } from "lucide-react";
import { fmtBytes } from "@/components/admin/ui";
import { Badge, EmptyState, Table, type BadgeTone, type Column } from "@/components/shell";
import FetchNotice from "../FetchNotice";
import { Panel } from "@/components/compute/ui";
import { lasted, utcText } from "./format";
import type { BackupList, BackupSet, OperationResult, Page } from "./types";

const TYPE_LABEL: Record<BackupSet["type"], string> = { full: "Full", diff: "Differential", incr: "Incremental" };
const RESULT: Record<OperationResult["status"], { tone: BadgeTone; label: string }> = { running: { tone: "info", label: "Running" }, ok: { tone: "ok", label: "Passed" }, failed: { tone: "err", label: "Failed" } };
const KIND_LABEL: Record<OperationResult["kind"], string> = { check: "Check", verify: "Verify", expire: "Expire" };

/** The backup sets in the repository, with the span of WAL the repository holds. */
export function SetsPanel({ list, error, onRetry }: { list: BackupList | null; error: string | null; onRetry: () => void }) {
  const columns: Column<BackupSet>[] = [
    { key: "label", header: "Backup", width: "18%", cell: (b) => <span className="mono text-[12px]">{b.label}</span> },
    { key: "type", header: "Type", width: "12%", cell: (b) => TYPE_LABEL[b.type] },
    { key: "finished", header: "Finished", width: "18%", cell: (b) => <span className="tnum">{utcText(b.finished_at)}</span> },
    { key: "size", header: "Database size", width: "12%", cell: (b) => <span className="tnum">{fmtBytes(b.size_bytes)}</span> },
    { key: "repo", header: "Stored", width: "10%", cell: (b) => <span className="tnum">{fmtBytes(b.repo_size_bytes)}</span> },
    { key: "base", header: "Builds on", width: "16%", cell: (b) => b.reference.length ? <span className="mono text-[12px]" title={b.reference.join(", ")}>{b.reference[b.reference.length - 1]}</span> : <span className="text-[var(--muted)]">Nothing</span> },
    { key: "wal", header: "WAL", cell: (b) => <span className="mono text-[12px]">{b.wal_start.slice(-8)} to {b.wal_stop.slice(-8)}</span> },
  ];
  const wal = list?.wal;
  return (
    <Panel title="Backups in the repository" bodyClassName="p-0"
      description={list ? `${list.backups.length} backup${list.backups.length === 1 ? "" : "s"}${wal?.min ? `. WAL from ${wal.min.slice(-8)} to ${wal.max?.slice(-8)}` : ""}${list.window.latest ? `. Can restore up to ${utcText(list.window.latest)}` : ""}` : undefined}>
      {error && <div className="p-4"><FetchNotice error={error} stale={list != null} what="the backups in the repository" onRetry={onRetry} /></div>}
      {!(error && !list) && (
        <Table columns={columns} rows={[...(list?.backups ?? [])].reverse()} rowKey={(b) => b.label} loading={!list} minWidth={900}
          empty={<EmptyState compact icon={<Archive />} title="The repository has no backups" description="Run the first backup to be able to restore." />} />
      )}
    </Panel>
  );
}

/** What check, verify and expire printed, newest first. */
export function ResultsPanel({ page, error, onRetry }: { page: Page<OperationResult> | null; error: string | null; onRetry: () => void }) {
  const columns: Column<OperationResult>[] = [
    { key: "kind", header: "Action", width: "12%", cell: (o) => KIND_LABEL[o.kind] },
    { key: "status", header: "Result", width: "12%", cell: (o) => <Badge tone={RESULT[o.status].tone} dot>{RESULT[o.status].label}</Badge> },
    { key: "when", header: "When", width: "20%", cell: (o) => <span className="tnum">{utcText(o.started_at)}</span> },
    { key: "took", header: "Took", width: "10%", cell: (o) => <span className="tnum">{o.finished_at ? lasted(Math.round((Date.parse(o.finished_at) - Date.parse(o.started_at)) / 1000)) : "Running"}</span> },
    { key: "out", header: "Output", cell: (o) => (
      <details><summary className="cursor-pointer truncate text-[12px] text-[var(--muted)]">{o.output.split("\n")[0] || "No output"}</summary>
        <pre className="mono mt-1 max-h-48 overflow-auto whitespace-pre-wrap text-[12px] leading-[18px]">{o.output}</pre></details>) },
  ];
  return (
    <Panel title="Check, verify and expire results" description="The latest runs and what pgBackRest said" bodyClassName="p-0">
      {error && <div className="p-4"><FetchNotice error={error} stale={page != null} what="the results" onRetry={onRetry} /></div>}
      {!(error && !page) && (
        <Table columns={columns} rows={page?.items ?? []} rowKey={(o) => String(o.id)} loading={!page} minWidth={800}
          empty={<EmptyState compact icon={<ClipboardCheck />} title="Nothing run yet" description="Check, verify and expire results are kept here." />} />
      )}
    </Panel>
  );
}
