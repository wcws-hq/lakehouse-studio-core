// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import Link from "next/link";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { EmptyState, IconButton, Select, Table, type Column } from "@/components/shell";
import { ExportMenu } from "@/components/export";
import { useFetch } from "../api";
import { projectHref } from "../ProjectShell";
import { Card, LoadError, StatusChip, statusLabel, whenShort } from "../ui";
import type { BatchItem, Page } from "../types";
import { DocLink } from "../evaluation/DocLink";

const PAGE = 50;
const ITEM_STATUSES: BatchItem["status"][] = ["pending", "running", "succeeded", "failed", "skipped", "cancelled"];

/** Every item of a batch with its status, attempts and error; filter by status, page through, and open the document or its run in the viewer. */
export function BatchItemsTable({ batchId, projectId, intervalMs, status, onStatus }: { batchId: string; projectId: string; intervalMs: number; status: string; onStatus: (s: string) => void }) {
  const [offset, setOffset] = useState(0);
  const query = `limit=${PAGE}&offset=${offset}${status ? `&status=${encodeURIComponent(status)}` : ""}`;
  const items = useFetch<Page<BatchItem>>(`/api/docintel/batches/${encodeURIComponent(batchId)}/items?${query}`, intervalMs);
  const rows = items.data?.items ?? [];
  const total = items.data?.total ?? 0;

  const columns: Column<BatchItem>[] = [
    { key: "ref", header: "Item", width: "26%", cell: (i) => <span className="block truncate font-mono text-[12px]" title={i.ref}>{i.ref}</span> },
    { key: "status", header: "Status", width: "104px", cell: (i) => <StatusChip status={i.status} /> },
    { key: "attempts", header: "Attempts", width: "76px", align: "right", cell: (i) => <span className="tabular-nums">{i.attempts}</span> },
    { key: "error", header: "Error", cell: (i) => (i.error
      ? <span className="block truncate text-[12px]" title={`${i.error.code ?? ""} ${i.error.message ?? ""}`.trim()}><span className="font-mono text-[var(--err)]">{i.error.code ?? "error"}</span>{i.error.message ? ` ${i.error.message}` : ""}{i.error.retryable === true ? " (retryable)" : ""}</span>
      : <span className="text-[var(--faint)]">-</span>) },
    { key: "doc", header: "Document", width: "17%", cell: (i) => (i.document_id ? <DocLink projectId={projectId} documentId={i.document_id} /> : <span className="text-[var(--faint)]">-</span>) },
    { key: "run", header: "Run", width: "64px", cell: (i) => (i.document_id && i.run_id
      ? <Link href={`${projectHref(projectId, "documents", i.document_id)}?run=${encodeURIComponent(i.run_id)}`} className="text-[var(--accent-text)] hover:underline">Open</Link> : <span className="text-[var(--faint)]">-</span>) },
    { key: "finished", header: "Finished", width: "140px", cell: (i) => (i.finished_at ? whenShort(i.finished_at) : <span className="text-[var(--faint)]">-</span>) },
  ];

  return (
    <Card flush title="Items" hint={status ? `${statusLabel(status)} items of this batch.` : "Every document of this batch."}
      actions={<>
        <Select aria-label="Filter items by status" value={status} className="w-[160px]" onChange={(v) => { onStatus(v); setOffset(0); }}
          options={[{ value: "", label: "All items" }, ...ITEM_STATUSES.map((s) => ({ value: s, label: statusLabel(s) }))]} />
        <ExportMenu fileName={`batch-${batchId}-items`} subject="items" variant="icon" disabled={rows.length === 0}
          frame={() => ({ columns: [{ name: "Item" }, { name: "Status" }, { name: "Attempts", type: "BIGINT" }, { name: "Error code" }, { name: "Error message" }, { name: "Document" }, { name: "Run" }, { name: "Finished", type: "TIMESTAMP" }],
            rows: rows.map((i) => [i.ref, i.status, i.attempts, i.error?.code ?? null, i.error?.message ?? null, i.document_id, i.run_id, i.finished_at]) })} />
      </>}>
      {items.error ? <LoadError compact title="The items could not be loaded" message={items.error} onRetry={items.reload} /> : (
        <>
          <Table columns={columns} rows={rows} rowKey={(i) => String(i.id)} loading={!items.data} minWidth={900}
            empty={<EmptyState compact art="list" title={status ? `No ${statusLabel(status).toLowerCase()} items` : "No items yet"} description={status ? undefined : "The batch lists its documents once it has read the source."} />} />
          {total > PAGE && (
            <div className="flex items-center justify-end gap-2 border-t border-[var(--divider)] px-3 py-2 text-[12px] text-[var(--muted)]">
              <span>{offset + 1} to {Math.min(offset + PAGE, total)} of {total}</span>
              <IconButton label="Previous page" icon={<ChevronLeft />} size="sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))} />
              <IconButton label="Next page" icon={<ChevronRight />} size="sm" disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)} />
            </div>
          )}
        </>
      )}
    </Card>
  );
}
