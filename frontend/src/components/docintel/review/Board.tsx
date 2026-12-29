// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useMemo, useState } from "react";
import { EmptyState, cx } from "@/components/shell";
import { ApiError } from "@/app/lib";
import { api, useFetch } from "../api";
import { ConfidenceBar, LoadError, Notice, PaneSkeleton, StatusChip } from "../ui";
import type { Page, ReviewItem, ReviewStatus } from "../types";
import { Assignee, RESOLVED_STATUSES, SlaChip, filterParams, filtersActive, itemTitle, useNow, type ItemFilters } from "./shared";

const ACTIVE_COLUMNS: { status: ReviewStatus; label: string }[] = [
  { status: "open", label: "Open" }, { status: "in_review", label: "In review" }, { status: "escalated", label: "Escalated" },
];
const ACTIVE_LIMIT = 500;
const RESOLVED_EACH = 12;
const RESOLVED_SHOWN = 30;

function toQuery(params: Record<string, string | boolean | number | undefined>): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== "") q.set(k, String(v));
  return q.toString();
}

/** The newest resolved items of a queue: one request per resolved status (the API filters on one status at a time), merged by resolution time. */
function useResolved(projectId: string, queueId: string, filters: ItemFilters) {
  const [items, setItems] = useState<ReviewItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const key = JSON.stringify(filters);
  useEffect(() => {
    let alive = true;
    const base = { project_id: projectId, ...filterParams({ ...filters, queue: queueId, status: "" }), limit: RESOLVED_EACH };
    const load = () => Promise.all(RESOLVED_STATUSES.map((status) => api<Page<ReviewItem>>(`/api/docintel/review/items?${toQuery({ ...base, status })}`)))
      .then((pages) => {
        if (!alive) return;
        const all = pages.flatMap((p) => p.items).sort((a, b) => (b.resolved_at ?? b.updated_at).localeCompare(a.resolved_at ?? a.updated_at));
        setItems(all.slice(0, RESOLVED_SHOWN));
        setError(null);
      })
      .catch((e: unknown) => { if (alive) setError(e instanceof ApiError || e instanceof Error ? e.message : "The request failed"); });
    void load();
    const id = setInterval(() => void load(), 30_000);
    return () => { alive = false; clearInterval(id); };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `key` is the serialized `filters`
  }, [projectId, queueId, key, tick]);
  const reload = useCallback(() => setTick((t) => t + 1), []);
  return { items, error, reload };
}

function Card({ item, now, userName, onOpen }: { item: ReviewItem; now: number; userName: (u: string | null) => string; onOpen: (i: ReviewItem) => void }) {
  return (
    <button type="button" onClick={() => onOpen(item)} aria-label={`Review ${itemTitle(item)}`}
      className={cx("flex w-full cursor-pointer flex-col gap-2 rounded-lg border bg-[var(--surface-2)] p-3 text-left hover:border-[var(--muted)] hover:bg-[var(--surface-3)]",
        item.overdue ? "border-[var(--accent-6-line)]" : "border-[var(--line)]")}>
      <span className="flex items-start gap-2">
        <span className="min-w-0 flex-1 truncate font-medium" title={itemTitle(item)}>{itemTitle(item)}</span>
        <StatusChip status={item.priority} />
      </span>
      <span className="line-clamp-2 text-[12px] leading-4 text-[var(--muted)]">{item.reason || "No reason recorded"}</span>
      <span className="flex items-center gap-2">
        <span className="min-w-0 flex-1 text-[12px]"><Assignee username={item.assignee} name={userName} /></span>
        <ConfidenceBar value={item.confidence} compact />
      </span>
      {item.due_at && <SlaChip item={item} now={now} />}
      {item.status === "accepted" || item.status === "corrected" || item.status === "rejected" || item.status === "closed" ? <span><StatusChip status={item.status} /></span> : null}
    </button>
  );
}

function Column({ label, items, total, now, userName, onOpen, hint }: {
  label: string; items: ReviewItem[]; total?: number; now: number; userName: (u: string | null) => string; onOpen: (i: ReviewItem) => void; hint?: string;
}) {
  return (
    <section aria-label={`${label}, ${total ?? items.length} items`} className="flex w-[272px] shrink-0 flex-col rounded-xl border border-[var(--line)] bg-[var(--surface-1)] xl:w-auto xl:min-w-[220px] xl:flex-1">
      <header className="flex items-center gap-2 border-b border-[var(--divider)] px-3 py-2.5">
        <h3 className="text-[13px] font-semibold">{label}</h3>
        <span className="rounded-full bg-[var(--tag-bg)] px-1.5 text-[11px] leading-4 text-[var(--muted)]">{total ?? items.length}</span>
      </header>
      <div className="flex max-h-[calc(100vh-300px)] min-h-[120px] flex-col gap-2 overflow-auto p-2">
        {items.map((i) => <Card key={i.id} item={i} now={now} userName={userName} onOpen={onOpen} />)}
        {items.length === 0 && <p className="px-2 py-6 text-center text-[12px] text-[var(--faint)]">Nothing here</p>}
        {hint && items.length > 0 && <p className="px-2 py-1 text-center text-[12px] text-[var(--muted)]">{hint}</p>}
      </div>
    </section>
  );
}

/** Kanban view of a queue: Open, In review, Escalated and the latest Resolved items. A card opens the item in review mode. */
export function Board({ projectId, queueId, filters, userName, onOpen, resolvedCount }: {
  projectId: string; queueId: string; filters: ItemFilters; userName: (u: string | null) => string; onOpen: (i: ReviewItem) => void; resolvedCount: number;
}) {
  const now = useNow();
  const path = `/api/docintel/review/items?${toQuery({ project_id: projectId, ...filterParams({ ...filters, queue: queueId, status: "active" }), limit: ACTIVE_LIMIT })}`;
  const active = useFetch<Page<ReviewItem>>(path, 30_000);
  const resolved = useResolved(projectId, queueId, filters);
  const byStatus = useMemo(() => {
    const m = new Map<ReviewStatus, ReviewItem[]>();
    for (const i of active.data?.items ?? []) m.set(i.status, [...(m.get(i.status) ?? []), i]);
    return m;
  }, [active.data]);

  if (active.error && !active.data) return <LoadError title="The board could not be loaded" message={active.error} onRetry={active.reload} />;
  if (!active.data || !resolved.items) {
    return resolved.error && !resolved.items
      ? <LoadError title="The board could not be loaded" message={resolved.error} onRetry={resolved.reload} />
      : <PaneSkeleton rows={8} className="rounded-xl border border-[var(--line)] p-4" />;
  }
  if (active.data.total === 0 && resolved.items.length === 0) {
    return filtersActive(filters)
      ? <EmptyState compact art="search" title="No items match these filters" description="Change or clear the filters to see the board." />
      : <EmptyState art="list" title="This queue is empty" description="Items arrive when a policy rule flags a document for review into this queue, or when a result is less confident than the project allows. Set this queue as the project default in Settings to receive low-confidence results." />;
  }
  return (
    <div className="flex flex-col gap-3">
      {active.data.total > active.data.items.length && <Notice tone="info">The board shows the first {active.data.items.length} of {active.data.total} items still to review. Use the list view to see all of them.</Notice>}
      <div className="flex gap-3 overflow-x-auto pb-2">
        {ACTIVE_COLUMNS.map((c) => <Column key={c.status} label={c.label} items={byStatus.get(c.status) ?? []} now={now} userName={userName} onOpen={onOpen} />)}
        <Column label="Resolved" items={resolved.items} total={resolvedCount} now={now} userName={userName} onOpen={onOpen}
          hint={resolvedCount > resolved.items.length ? `The latest ${resolved.items.length} of ${resolvedCount}. The list view has the rest.` : undefined} />
      </div>
    </div>
  );
}
