// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ChevronLeft, ChevronRight, Plus } from "lucide-react";
import { Button, EmptyState, IconButton, Select, Table, type Column } from "@/components/shell";
import { LearnMore } from "@/components/help/LearnMore";
import { useDocAccess, useFetch } from "../api";
import { projectHref, useProjectCtx } from "../ProjectShell";
import { Card, LoadError, StatusChip, fmtCost, fmtNum, statusLabel, whenShort } from "../ui";
import type { BatchRecord, Page } from "../types";
import { BATCH_STATUSES, BatchProgress, fmtRate, isMoving, sourceSummary, throughputPerMinute } from "./shared";
import { NewBatchDialog } from "./NewBatchDialog";

const PAGE = 25;
const POLL_MS = 3000;

/** The Batches tab of a project: every batch with its progress, refreshed every few seconds while one is running. */
export function BatchesHome() {
  const { project, reload } = useProjectCtx();
  const router = useRouter();
  const access = useDocAccess();
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const [creating, setCreating] = useState(false);
  const [interval, setIntervalMs] = useState(0);
  const query = `project_id=${encodeURIComponent(project.id)}&limit=${PAGE}&offset=${offset}${status ? `&status=${encodeURIComponent(status)}` : ""}`;
  const batches = useFetch<Page<BatchRecord>>(`/api/docintel/batches?${query}`, interval);
  const rows = batches.data?.items ?? [];
  const total = batches.data?.total ?? 0;
  const anyLive = rows.some(isMoving);
  if (anyLive !== interval > 0) setIntervalMs(anyLive ? POLL_MS : 0);
  const open = (id: string) => router.push(projectHref(project.id, "batches", id));

  const columns: Column<BatchRecord>[] = [
    { key: "name", header: "Name", width: "17%", cell: (b) => <Link href={projectHref(project.id, "batches", b.id)} className="block truncate font-medium text-[var(--accent-text)] hover:underline" title={b.name || b.id} onClick={(e) => e.stopPropagation()}>{b.name || `Batch ${b.id.slice(-6)}`}</Link> },
    { key: "status", header: "Status", width: "130px", cell: (b) => <StatusChip status={b.status} /> },
    { key: "source", header: "Source", width: "20%", cell: (b) => { const t = sourceSummary(b.source); return <span className="block truncate text-[12px]" title={t}>{t}</span>; } },
    { key: "progress", header: "Progress", width: "210px", cell: (b) => <BatchProgress counts={b.counts} slim /> },
    { key: "failed", header: "Failed", width: "72px", align: "right", cell: (b) => <span className={`tabular-nums ${(b.counts.failed ?? 0) > 0 ? "font-medium text-[var(--err)]" : "text-[var(--muted)]"}`}>{fmtNum(b.counts.failed ?? 0)}</span> },
    { key: "review", header: "Review", width: "72px", align: "right", cell: (b) => <span className={`tabular-nums ${(b.counts.review ?? 0) > 0 ? "font-medium text-[var(--warn)]" : "text-[var(--muted)]"}`}>{fmtNum(b.counts.review ?? 0)}</span> },
    { key: "speed", header: "Speed", width: "84px", align: "right", cell: (b) => <span className="tabular-nums">{fmtRate(throughputPerMinute(b))}</span> },
    { key: "usage", header: "Usage", width: "130px", cell: (b) => <span className="block truncate text-[12px] tabular-nums" title={`${fmtNum(b.usage.tokens_in + b.usage.tokens_out)} tokens`}>{fmtCost(b.usage.cost_usd)}, {fmtNum(b.usage.tokens_in + b.usage.tokens_out)} tok</span> },
    { key: "created", header: "Created", width: "150px", cell: (b) => <><div className="truncate">{whenShort(b.created_at)}</div><div className="truncate text-[12px] text-[var(--muted)]">{b.created_by || "unknown"}</div></> },
  ];

  const none = !!batches.data && total === 0 && !status;
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <Select aria-label="Filter by status" value={status} onChange={(v) => { setStatus(v); setOffset(0); }} className="w-[180px]"
          options={[{ value: "", label: "All statuses" }, ...BATCH_STATUSES.map((s) => ({ value: s, label: statusLabel(s) }))]} />
        <div className="flex-1" />
        <LearnMore doc="docintel" anchor="batches" />
        <Button variant="primary" icon={<Plus />} disabled={!access?.run} title={access && !access.run ? "Your role cannot start batches" : undefined} onClick={() => setCreating(true)}>New batch</Button>
      </div>
      {batches.error ? <LoadError title="The batches could not be loaded" message={batches.error} onRetry={batches.reload} />
        : none ? (
          <EmptyState art="folder" title="No batches yet"
            description="A batch processes a whole volume folder, a table of file paths or a list of paths through this project, with progress, retries and limits."
            action={access?.run ? <Button variant="primary" icon={<Plus />} onClick={() => setCreating(true)}>New batch</Button> : undefined} />
        ) : (
          <Card flush>
            <Table columns={columns} rows={rows} rowKey={(b) => b.id} onRowClick={(b) => open(b.id)} loading={!batches.data} minWidth={1180}
              empty={<EmptyState compact art="search" title={`No ${statusLabel(status).toLowerCase()} batches`} />} />
            {total > PAGE && (
              <div className="flex items-center justify-end gap-2 border-t border-[var(--divider)] px-3 py-2 text-[12px] text-[var(--muted)]">
                <span>{offset + 1} to {Math.min(offset + PAGE, total)} of {total}</span>
                <IconButton label="Previous page" icon={<ChevronLeft />} size="sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))} />
                <IconButton label="Next page" icon={<ChevronRight />} size="sm" disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)} />
              </div>
            )}
          </Card>
        )}
      {creating && <NewBatchDialog onClose={() => setCreating(false)} onCreated={(made) => { setCreating(false); reload(); open(made.id); }} />}
    </div>
  );
}
