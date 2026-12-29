// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { useParams, usePathname, useRouter, useSearchParams } from "next/navigation";
import { ClipboardCheck, Clock, Pencil, Play, ShieldCheck } from "lucide-react";
import { Badge, Button, EmptyState, Page, PageHeader, Skeleton, Tabs } from "@/components/shell";
import { LearnMore } from "@/components/help/LearnMore";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { useDocAccess } from "../api";
import { projectCrumbs, projectHref, useProjectCtx } from "../ProjectShell";
import { LoadError, StatusChip } from "../ui";
import type { ReviewItem } from "../types";
import { Board } from "./Board";
import { ItemsList } from "./ItemsList";
import { QueueDialog } from "./QueueDialog";
import { CountsBar, queueHref } from "./ReviewHome";
import { ReviewMode } from "./ReviewMode";
import { useReviewSession } from "./session";
import { AvatarStack, ItemFiltersBar, NO_FILTERS, useQueues, useUsers, type ItemFilters } from "./shared";

type View = "board" | "list";

/** `/review/[queue]`: the board or list of one queue, and the review mode (`?mode=review`, or any link with `?item=`). */
export function QueuePage() {
  const { queue: queueParam } = useParams<{ queue: string }>();
  const queueId = decodeURIComponent(queueParam);
  const { project, reload: reloadProject } = useProjectCtx();
  const router = useRouter();
  const pathname = usePathname();
  const search = useSearchParams();
  const access = useDocAccess();
  const { queues, error, reload } = useQueues(project.id);
  const users = useUsers();
  const session = useReviewSession();
  const [filters, setFilters] = useState<ItemFilters>(NO_FILTERS);
  const [editing, setEditing] = useState(false);
  const [sharing, setSharing] = useState(false);

  const view: View = search.get("view") === "list" ? "list" : "board";
  const reviewing = search.get("mode") === "review" || search.get("item") !== null;
  const queue = queues?.find((q) => q.id === queueId) ?? null;
  const manage = !!access?.manage;
  const canRun = !!access?.run;
  const refresh = () => { reload(); reloadProject(); };

  if (error && !queues) {
    return <Page><LoadError title="This queue could not be loaded" message={error} onRetry={reload} /></Page>;
  }
  if (!queues) {
    return (
      <Page>
        <Skeleton className="mb-3 h-3 w-56" />
        <Skeleton className="mb-4 h-8 w-72" />
        <Skeleton className="h-[320px] rounded-xl" />
      </Page>
    );
  }
  if (!queue) {
    return (
      <Page>
        <EmptyState art="search" title="This queue does not exist" description="It may have been deleted, or you may not have access to it."
          action={<Button variant="primary" href={projectHref(project.id, "review")}>Back to the review queues</Button>} />
      </Page>
    );
  }

  const exitReview = () => { refresh(); router.push(`${projectHref(project.id, "review", queue.id)}${view === "list" ? "?view=list" : ""}`); };
  if (reviewing) {
    return <ReviewMode project={project} queue={queue} queues={queues} session={session} userName={users.name} canRun={canRun} onExit={exitReview} />;
  }

  const waiting = (queue.counts.open ?? 0) + (queue.counts.in_review ?? 0);
  const escalation = queues.find((q) => q.id === queue.escalation_queue);
  const openItem = (it: ReviewItem) => router.push(queueHref(project.id, queue.id, it.id));
  const viewHref = (v: View) => `${pathname}${v === "list" ? "?view=list" : ""}`;

  return (
    <Page>
      <PageHeader icon={<ClipboardCheck />} iconHue="amber" title={queue.name} breadcrumb={projectCrumbs(project, { label: "Review", segment: "review" }, queue.name)}
        description={queue.description || "No description."}
        actions={<>
          <LearnMore doc="docintel" anchor="review-queues" />
          <Button icon={<Pencil />} disabled={!manage} onClick={() => setEditing(true)}>Edit</Button>
          <Button icon={<ShieldCheck />} disabled={!manage} onClick={() => setSharing(true)}>Permissions</Button>
          <Button variant="primary" icon={<Play />} disabled={!canRun || waiting === 0} onClick={() => router.push(`${projectHref(project.id, "review", queue.id)}?mode=review`)}
            title={waiting === 0 ? "Nothing is waiting in this queue" : !canRun ? "Your role cannot review items" : undefined}>Start reviewing</Button>
        </>} />

      <div className="mb-4 grid gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)]">
        <dl className="grid grid-cols-2 gap-x-4 gap-y-2 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4 text-[13px]">
          <dt className="text-[var(--muted)]">Deadline</dt>
          <dd className="flex items-center gap-1.5"><Clock size={13} aria-hidden className="text-[var(--muted)]" />{queue.sla_hours ? `${queue.sla_hours} hours after creation` : "No SLA"}</dd>
          <dt className="text-[var(--muted)]">New items</dt><dd><StatusChip status={queue.default_priority} /></dd>
          <dt className="text-[var(--muted)]">Assignees</dt><dd><AvatarStack users={queue.assignees} name={(u) => users.name(u)} /></dd>
          <dt className="text-[var(--muted)]">Escalates to</dt><dd>{escalation ? <Badge tone="warn">{escalation.name}</Badge> : <span className="text-[var(--faint)]">No escalation queue</span>}</dd>
        </dl>
        <div className="rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4"><CountsBar counts={queue.counts} /></div>
      </div>

      <Tabs value={view} className="mb-3" tabs={[{ value: "board", label: "Board", href: viewHref("board") }, { value: "list", label: "List", href: viewHref("list") }]} />
      <div className="mb-3"><ItemFiltersBar value={filters} onChange={setFilters} hideStatus={view === "board"} /></div>

      {view === "board" ? (
        <Board projectId={project.id} queueId={queue.id} filters={filters} userName={users.name} onOpen={openItem} resolvedCount={queue.counts.resolved ?? 0} />
      ) : (
        <ItemsList projectId={project.id} queueId={queue.id} filters={filters} onClearFilters={() => setFilters(NO_FILTERS)} userName={users.name} bulk canRun={canRun}
          onOpen={openItem} onChanged={refresh} exportName={`review-${queue.name}`}
          empty={<EmptyState compact art="list" title="This queue is empty" description="Items arrive when a policy rule flags a document for review into this queue, or when a result is less confident than the project allows. Set this queue as the project default in Settings to receive low-confidence results." />} />
      )}

      {editing && <QueueDialog projectId={project.id} queue={queue} queues={queues} onClose={() => setEditing(false)} onSaved={() => { setEditing(false); refresh(); }} />}
      {sharing && <ObjectAccessDialog open kind="docintel-queue" objectId={queue.id} title={queue.name} onClose={() => setSharing(false)} />}
    </Page>
  );
}
