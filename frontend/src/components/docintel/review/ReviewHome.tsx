// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ClipboardCheck, Clock, MoreVertical, Pencil, Play, Plus, ShieldCheck, Trash2 } from "lucide-react";
import { Button, EmptyState, IconButton, Menu, Skeleton, toast } from "@/components/shell";
import { LearnMore } from "@/components/help/LearnMore";
import { ConfirmDialog } from "@/components/ml/ui";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { send, useDocAccess } from "../api";
import { projectHref, useProjectCtx } from "../ProjectShell";
import { LoadError, Notice, StatusChip, fmtNum } from "../ui";
import type { QueueRecord, ReviewItem } from "../types";
import { QueueDialog } from "./QueueDialog";
import { ItemsList } from "./ItemsList";
import { AvatarStack, ItemFiltersBar, NO_FILTERS, useQueues, useUsers, type ItemFilters } from "./shared";

/** Where a queue's work starts: its page, or its review mode on one item. */
export function queueHref(projectId: string, queueId: string, itemId?: string): string {
  return itemId ? `${projectHref(projectId, "review", queueId)}?mode=review&item=${encodeURIComponent(itemId)}` : projectHref(projectId, "review", queueId);
}

/** Segments of the bar under a queue's counts. Overdue items are a subset of open and in review, so they are shown as text, not as a segment. */
const BAR: { key: "open" | "in_review" | "resolved"; label: string; color: string }[] = [
  { key: "open", label: "Open", color: "var(--info)" }, { key: "in_review", label: "In review", color: "var(--accent-2)" }, { key: "resolved", label: "Resolved", color: "var(--ok)" },
];

export function CountsBar({ counts }: { counts: QueueRecord["counts"] }) {
  const total = BAR.reduce((n, b) => n + (counts[b.key] ?? 0), 0);
  return (
    <div>
      <div className="flex h-1.5 overflow-hidden rounded-full bg-[var(--surface-4)]" role="img" aria-label={BAR.map((b) => `${counts[b.key] ?? 0} ${b.label.toLowerCase()}`).join(", ")}>
        {total > 0 && BAR.map((b) => ((counts[b.key] ?? 0) > 0 ? <span key={b.key} style={{ width: `${((counts[b.key] ?? 0) / total) * 100}%`, background: b.color }} /> : null))}
      </div>
      <dl className="mt-2 grid grid-cols-4 gap-2 text-[12px]">
        {BAR.map((b) => (
          <div key={b.key}>
            <dt className="flex items-center gap-1.5 text-[var(--muted)]"><span className="size-2 rounded-full" style={{ background: b.color }} />{b.label}</dt>
            <dd className="text-[15px] font-semibold tabular-nums">{fmtNum(counts[b.key] ?? 0)}</dd>
          </div>
        ))}
        <div>
          <dt className="flex items-center gap-1.5 text-[var(--muted)]"><Clock size={12} />Overdue</dt>
          <dd className={counts.overdue ? "text-[15px] font-semibold tabular-nums text-[var(--err)]" : "text-[15px] font-semibold tabular-nums"}>{fmtNum(counts.overdue ?? 0)}</dd>
        </div>
      </dl>
    </div>
  );
}

function QueueCard({ q, projectId, userName, manage, onEdit, onShare, onDelete }: {
  q: QueueRecord; projectId: string; userName: (u: string) => string; manage: boolean; onEdit: () => void; onShare: () => void; onDelete: () => void;
}) {
  const waiting = (q.counts.open ?? 0) + (q.counts.in_review ?? 0);
  return (
    <section aria-label={`Queue ${q.name}`} className="flex min-w-0 flex-col gap-3 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4 shadow-[var(--shadow-card)]">
      <header className="flex items-start gap-2">
        <div className="min-w-0 flex-1">
          <Link href={queueHref(projectId, q.id)} className="block truncate text-[14px] font-semibold hover:text-[var(--accent-text)]" title={q.name}>{q.name}</Link>
          <p className="mt-0.5 line-clamp-2 min-h-8 text-[12px] leading-4 text-[var(--muted)]">{q.description || "No description"}</p>
        </div>
        <Menu align="end" trigger={<IconButton label={`Actions for queue ${q.name}`} icon={<MoreVertical />} size="sm" />} items={[
          { label: "Open queue", href: queueHref(projectId, q.id) },
          { label: "Start reviewing", icon: <Play />, href: `${queueHref(projectId, q.id)}?mode=review`, disabled: waiting === 0 },
          { type: "separator" },
          { label: "Edit queue", icon: <Pencil />, disabled: !manage, onSelect: onEdit },
          { label: "Permissions", icon: <ShieldCheck />, disabled: !manage, onSelect: onShare },
          { type: "separator" },
          { label: "Delete queue", icon: <Trash2 />, danger: true, disabled: !manage, onSelect: onDelete },
        ]} />
      </header>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 text-[12px]">
        <span className="inline-flex items-center gap-1 text-[var(--muted)]"><Clock size={13} />{q.sla_hours ? `SLA ${q.sla_hours} h` : "No SLA"}</span>
        <span className="inline-flex items-center gap-1 text-[var(--muted)]">New items <StatusChip status={q.default_priority} /></span>
        <span className="ml-auto"><AvatarStack users={q.assignees} name={userName} /></span>
      </div>
      <CountsBar counts={q.counts} />
      <div className="mt-auto flex gap-2">
        <Button size="sm" href={queueHref(projectId, q.id)}>Open</Button>
        <Button size="sm" variant="primary" icon={<Play />} href={`${queueHref(projectId, q.id)}?mode=review`} aria-disabled={waiting === 0} tabIndex={waiting === 0 ? -1 : undefined}
          className={waiting === 0 ? "pointer-events-none opacity-50" : undefined}>Start reviewing</Button>
      </div>
    </section>
  );
}

/** The Review tab of a project: its queues with their workload, the form to create one, and every item across all queues. */
export function ReviewHome() {
  const { project, reload: reloadProject } = useProjectCtx();
  const router = useRouter();
  const access = useDocAccess();
  const { queues, error, reload } = useQueues(project.id);
  const users = useUsers();
  const [filters, setFilters] = useState<ItemFilters>(NO_FILTERS);
  const [editing, setEditing] = useState<QueueRecord | "new" | null>(null);
  const [sharing, setSharing] = useState<QueueRecord | null>(null);
  const [deleting, setDeleting] = useState<QueueRecord | null>(null);
  const manage = !!access?.manage;
  const defaultQueue = project.settings.default_queue;
  const defaultName = defaultQueue && queues ? queues.find((q) => q.id === defaultQueue || q.name === defaultQueue)?.name : undefined;

  const refresh = () => { reload(); reloadProject(); };

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-wrap items-center gap-3">
        <div className="min-w-0 flex-1">
          <h2 className="text-[16px] font-semibold">Review queues</h2>
          <p className="text-[var(--muted)]">People check what the model was unsure about. Their corrections train the classifier and tune the confidence.</p>
        </div>
        <LearnMore doc="docintel" anchor="review-queues" />
        <Button variant="primary" icon={<Plus />} disabled={!manage} title={access && !manage ? "Your role cannot create queues" : undefined} onClick={() => setEditing("new")}>New queue</Button>
      </div>

      {error && !queues ? <LoadError title="Queues could not be loaded" message={error} onRetry={reload} />
        : !queues ? (
          <div className="grid gap-3 md:grid-cols-2 2xl:grid-cols-3" role="status" aria-label="Loading queues">
            {[0, 1, 2].map((i) => <Skeleton key={i} className="h-[200px] rounded-xl" />)}
          </div>
        ) : queues.length === 0 ? (
          <EmptyState art="list" title="No review queues yet"
            description={<>A review item is created when a decision policy rule flags a document for review, or when its confidence falls below the threshold. Create a queue, then pick it as the project default queue in Settings so those items have somewhere to go.</>}
            action={<Button variant="primary" icon={<Plus />} disabled={!manage} onClick={() => setEditing("new")}>Create the first queue</Button>} />
        ) : (
          <>
            {!defaultName && <Notice tone="info">No default queue is set, so review items created by confidence alone are not routed. Choose one in <Link href={projectHref(project.id, "settings")} className="text-[var(--link)] hover:underline">project settings</Link>; policy rules can also name a queue.</Notice>}
            <div className="grid gap-3 md:grid-cols-2 2xl:grid-cols-3">
              {queues.map((q) => (
                <QueueCard key={q.id} q={q} projectId={project.id} userName={users.name} manage={manage} onEdit={() => setEditing(q)} onShare={() => setSharing(q)} onDelete={() => setDeleting(q)} />
              ))}
            </div>
          </>
        )}

      <section aria-labelledby="all-items" className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <ClipboardCheck size={16} className="text-[var(--muted)]" aria-hidden />
          <h2 id="all-items" className="text-[16px] font-semibold">All items</h2>
          <span className="text-[var(--muted)]">across every queue</span>
        </div>
        <ItemFiltersBar value={filters} onChange={setFilters} queues={queues ?? undefined} />
        <ItemsList projectId={project.id} filters={filters} onClearFilters={() => setFilters(NO_FILTERS)} queues={queues ?? []} userName={users.name}
          canRun={!!access?.run} onOpen={(it: ReviewItem) => router.push(queueHref(project.id, it.queue_id, it.id))} onChanged={refresh} exportName={`review-items-${project.name}`}
          empty={<EmptyState compact art="list" title="Nothing to review" description="Items appear here when a policy rule flags a document for review or a result is less confident than the project allows. Process documents from the Documents tab to see them." />} />
      </section>

      {editing && (
        <QueueDialog projectId={project.id} queue={editing === "new" ? null : editing} queues={queues ?? []}
          onClose={() => setEditing(null)} onSaved={() => { setEditing(null); refresh(); }} />
      )}
      {sharing && <ObjectAccessDialog open kind="docintel-queue" objectId={sharing.id} title={sharing.name} onClose={() => setSharing(null)} />}
      {deleting && (
        <ConfirmDialog title={`Delete queue ${deleting.name}?`} confirmLabel="Delete queue" onCancel={() => setDeleting(null)}
          message={<>This removes the queue with its {fmtNum((deleting.counts.open ?? 0) + (deleting.counts.in_review ?? 0) + (deleting.counts.resolved ?? 0))} review items and their history. The documents stay. This cannot be undone.</>}
          onConfirm={async () => { await send("DELETE", `/api/docintel/queues/${encodeURIComponent(deleting.id)}`); toast.success(`Deleted queue ${deleting.name}`); setDeleting(null); refresh(); }} />
      )}
    </div>
  );
}
