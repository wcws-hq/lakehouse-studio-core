// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useRef, useState, type ReactNode } from "react";
import { ChevronLeft, ChevronRight, UserCheck, UserPlus } from "lucide-react";
import { PersonSelect } from "@/components/directory/PersonSelect";
import { Button, EmptyState, IconButton, Table, toast, type Column } from "@/components/shell";
import { ExportMenu } from "@/components/export";
import { ApiError } from "@/app/lib";
import { send, usePaged } from "../api";
import { ConfidenceBar, LoadError, StatusChip, whenShort } from "../ui";
import type { QueueRecord, ReviewActionIn, ReviewItem } from "../types";
import { Assignee, SlaChip, filterParams, filtersActive, isActive, itemTitle, useNow, type ItemFilters } from "./shared";

const PAGE_SIZE = 25;

/**
 * Page of review items for a set of filters (GET /api/docintel/review/items), refreshed every 30 s. With `bulk`, active rows can be selected and assigned
 * to a person or claimed (POST .../actions and .../claim, one request per item with its own version token).
 */
export function ItemsList({ projectId, queueId, filters, onClearFilters, queues, userName, bulk, canRun, onOpen, onChanged, empty, exportName }: {
  projectId: string; queueId?: string; filters: ItemFilters; onClearFilters: () => void; queues?: QueueRecord[]; userName: (u: string | null) => string;
  bulk?: boolean; canRun: boolean; onOpen: (item: ReviewItem) => void; onChanged?: () => void; empty: ReactNode; exportName: string;
}) {
  const now = useNow();
  const { data, error, reload, offset, setOffset, pageSize } = usePaged<ReviewItem>("/api/docintel/review/items", { project_id: projectId, ...filterParams({ ...filters, queue: queueId ?? filters.queue }) }, PAGE_SIZE, 30_000);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [assignee, setAssignee] = useState("");
  const [busy, setBusy] = useState(false);
  const inflight = useRef(false);
  const queueName = useMemo(() => new Map((queues ?? []).map((q) => [q.id, q.name])), [queues]);
  const items = data?.items ?? [];
  const total = data?.total ?? 0;
  const pageKey = `${offset}|${JSON.stringify(filters)}`;
  const [seenPage, setSeenPage] = useState(pageKey);
  if (seenPage !== pageKey) {
    setSeenPage(pageKey);
    setSelected(new Set());
  }

  const selectable = items.filter((i) => isActive(i.status));
  const allSelected = selectable.length > 0 && selectable.every((i) => selected.has(i.id));
  const toggle = (id: string) => setSelected((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });

  async function assignSelected(target: string | "me") {
    if (inflight.current) return;
    inflight.current = true;
    setBusy(true);
    const chosen = items.filter((i) => selected.has(i.id));
    let done = 0;
    let stale = 0;
    let failed: string | null = null;
    for (const it of chosen) {
      try {
        if (target === "me") await send<ReviewItem>("POST", `/api/docintel/review/items/${encodeURIComponent(it.id)}/claim`, { expected_version: it.version }, true);
        else {
          const body: ReviewActionIn = { action: "assign", expected_version: it.version, assignee: target };
          await send<ReviewItem>("POST", `/api/docintel/review/items/${encodeURIComponent(it.id)}/actions`, body, true);
        }
        done++;
      } catch (e) {
        if (e instanceof ApiError && e.status === 409) stale++;
        else failed = e instanceof Error ? e.message : "The request failed";
      }
    }
    const who = target === "me" ? "to you" : `to ${userName(target)}`;
    if (failed) toast.error(`${done} of ${chosen.length} items assigned ${who}. ${failed}`);
    else if (stale) toast.warning(`${done} of ${chosen.length} items assigned ${who}. ${stale} changed in the meantime and were skipped.`);
    else toast.success(`${done} ${done === 1 ? "item" : "items"} assigned ${who}`);
    setSelected(new Set());
    setBusy(false);
    inflight.current = false;
    reload();
    onChanged?.();
  }

  const columns: Column<ReviewItem>[] = [
    ...(bulk ? [{
      key: "select", header: (
        <input type="checkbox" aria-label="Select all open items on this page" checked={allSelected} disabled={selectable.length === 0 || !canRun} className="size-4 accent-[var(--accent)]"
          onChange={() => setSelected(allSelected ? new Set() : new Set(selectable.map((i) => i.id)))} />
      ), width: "40px", cell: (it: ReviewItem) => (
        <input type="checkbox" aria-label={`Select ${itemTitle(it)}`} checked={selected.has(it.id)} disabled={!isActive(it.status) || !canRun} className="size-4 accent-[var(--accent)]"
          onClick={(e) => e.stopPropagation()} onChange={() => toggle(it.id)} />
      ),
    }] : []),
    { key: "document", header: "Document", width: "260px", cell: (it) => (
      <>
        <div className="truncate font-medium" title={itemTitle(it)}>{itemTitle(it)}</div>
        <div className="truncate text-[12px] text-[var(--muted)]" title={it.reason}>{it.reason || "No reason recorded"}</div>
      </>
    ) },
    ...(queues ? [{ key: "queue", header: "Queue", width: "140px", cell: (it: ReviewItem) => <span className="truncate" title={queueName.get(it.queue_id)}>{queueName.get(it.queue_id) ?? it.queue_id}</span> }] : []),
    { key: "status", header: "Status", width: "110px", cell: (it) => <StatusChip status={it.status} /> },
    { key: "priority", header: "Priority", width: "100px", cell: (it) => <StatusChip status={it.priority} /> },
    { key: "assignee", header: "Assignee", width: "140px", cell: (it) => <Assignee username={it.assignee} name={userName} /> },
    { key: "due", header: "Due", width: "130px", cell: (it) => <SlaChip item={it} now={now} /> },
    { key: "confidence", header: "Confidence", width: "92px", align: "right", cell: (it) => <ConfidenceBar value={it.confidence} compact /> },
    { key: "updated", header: "Updated", width: "130px", cell: (it) => <span className="text-[var(--muted)]">{whenShort(it.updated_at)}</span> },
  ];

  const first = total === 0 ? 0 : offset + 1;
  const last = Math.min(total, offset + pageSize);
  const exportFrame = () => ({
    columns: [{ name: "document" }, { name: "reason" }, { name: "queue" }, { name: "status" }, { name: "priority" }, { name: "assignee" }, { name: "due_at", type: "TIMESTAMP" }, { name: "confidence", type: "DOUBLE" }, { name: "updated_at", type: "TIMESTAMP" }],
    rows: items.map((i) => [itemTitle(i), i.reason, queueName.get(i.queue_id) ?? i.queue_id, i.status, i.priority, i.assignee ?? "", i.due_at, i.confidence ?? null, i.updated_at]),
  });

  if (error && !data) return <LoadError title="Review items could not be loaded" message={error} onRetry={reload} />;
  return (
    <div className="flex flex-col gap-2">
      {bulk && selected.size > 0 && (
        <div role="region" aria-label="Actions for the selected items" className="flex flex-wrap items-center gap-2 rounded-lg border border-[var(--accent-line)] bg-[var(--accent-bg)] px-3 py-2">
          <span className="font-medium">{selected.size} selected</span>
          <PersonSelect value={assignee} onChange={setAssignee} label="Assign selected items to" emptyLabel="Assign to" className="w-[230px]" />
          <Button icon={<UserPlus />} disabled={!assignee || busy} loading={busy} onClick={() => void assignSelected(assignee)}>Assign</Button>
          <Button icon={<UserCheck />} disabled={busy} onClick={() => void assignSelected("me")}>Claim for me</Button>
          <Button variant="ghost" onClick={() => setSelected(new Set())} disabled={busy}>Clear selection</Button>
        </div>
      )}
      <div className="overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--surface-1)]">
        <Table columns={columns} rows={items} rowKey={(i) => i.id} loading={!data} minWidth={bulk ? 1160 : 1120} onRowClick={onOpen}
          rowClassName={(i) => (i.overdue && isActive(i.status) ? "shadow-[inset_2px_0_0_var(--err)]" : undefined)}
          empty={filtersActive(filters)
            ? <EmptyState compact art="search" title="No items match these filters" description="Change or clear the filters to see more." action={<Button onClick={onClearFilters}>Clear filters</Button>} />
            : empty} />
      </div>
      <div className="flex flex-wrap items-center gap-2 text-[12px] text-[var(--muted)]">
        <span aria-live="polite">{total === 0 ? "No items" : `${first}-${last} of ${total}`}</span>
        <span className="ml-auto flex items-center gap-1">
          <ExportMenu frame={exportFrame} fileName={exportName} variant="icon" subject="review items" disabled={items.length === 0} align="end" />
          <IconButton label="Previous page" icon={<ChevronLeft />} size="sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - pageSize))} />
          <IconButton label="Next page" icon={<ChevronRight />} size="sm" disabled={offset + pageSize >= total} onClick={() => setOffset(offset + pageSize)} />
        </span>
      </div>
    </div>
  );
}
