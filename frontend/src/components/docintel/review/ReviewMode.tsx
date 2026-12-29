// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { ArrowLeft, Ban, Check, ChevronLeft, ChevronRight, CornerUpRight, Eraser, Send, SkipForward, Undo2 } from "lucide-react";
import { Button, EmptyState, IconButton, Skeleton, Tabs, toast } from "@/components/shell";
import { LearnMore } from "@/components/help/LearnMore";
import { ApiError } from "@/app/lib";
import { DocumentViewer } from "@/components/docintel/viewer/DocumentViewer";
import { api, send } from "../api";
import { projectHref } from "../ProjectShell";
import { Kbd, LoadError } from "../ui";
import type { ConfigRef, Page, ProjectRecord, QueueRecord, ReviewActionIn, ReviewItem, ReviewItemDetail } from "../types";
import { ActivityPanel } from "./ActivityPanel";
import { EscalateDialog, RejectDialog } from "./ActionDialogs";
import { FieldsPanel } from "./FieldsPanel";
import { ItemHeader } from "./ItemHeader";
import { KeyboardHelp } from "./KeyboardHelp";
import { LabelPanel } from "./LabelPanel";
import { fieldRows, proposedLabels, proposedValues } from "./fields";
import { isDirty, useDrafts, type Draft, type Outcome, type ReviewSession } from "./session";
import { isActive, itemTitle, useNow } from "./shared";

type PanelTab = "review" | "activity";
type Body = Omit<ReviewActionIn, "expected_version">;

/** Keys must not fire while the reviewer types in a box, an editor or a list. */
function isTyping(t: EventTarget | null): boolean {
  const el = t as HTMLElement | null;
  if (!el || !el.tagName) return false;
  if (el.isContentEditable || el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT") return true;
  const role = el.getAttribute("role");
  return role === "combobox" || role === "textbox" || el.closest(".monaco-editor") !== null;
}

function fmtSeconds(ms: number): string {
  const s = Math.round(ms / 1000);
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`;
}

/** The review item behind `id` with its actions, document and run. `apply` merges the item an action answered with, so the next action carries the new version. */
function useItemDetail(id: string | null) {
  const [data, setData] = useState<ReviewItemDetail | null>(null);
  const [failure, setFailure] = useState<{ id: string; message: string } | null>(null);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!id) return;
    let alive = true;
    api<ReviewItemDetail>(`/api/docintel/review/items/${encodeURIComponent(id)}`)
      .then((d) => { if (alive) { setData(d); setFailure(null); } })
      .catch((e: unknown) => { if (alive) setFailure({ id, message: e instanceof Error ? e.message : "The item could not be loaded" }); });
    return () => { alive = false; };
  }, [id, tick]);
  const reload = useCallback(() => setTick((t) => t + 1), []);
  const apply = useCallback((it: ReviewItem) => {
    setData((d) => (d && d.item.id === it.id ? { ...d, item: { ...d.item, ...it, document_name: it.document_name ?? d.item.document_name, confidence: it.confidence ?? d.item.confidence } } : d));
  }, []);
  return { detail: data && data.item.id === id ? data : null, error: failure && failure.id === id ? failure.message : null, reload, apply };
}

/**
 * Review mode of a queue: the document with its overlays on one side, the item panel on the other, and the decision bar below. Everything can be
 * done from the keyboard; `?` lists the keys. The URL carries the item (`?mode=review&item=<id>`), so a reload or a shared link returns to it.
 */
export function ReviewMode({ project, queue, queues, session, userName, canRun, onExit }: {
  project: ProjectRecord; queue: QueueRecord; queues: QueueRecord[]; session: ReviewSession; userName: (u: string | null) => string; canRun: boolean; onExit: () => void;
}) {
  const router = useRouter();
  const params = useSearchParams();
  const itemParam = params.get("item");
  const base = projectHref(project.id, "review", queue.id);
  const now = useNow(15_000);
  const drafts = useDrafts();

  // The items to work through: the open ones of the queue by priority and deadline, fixed when the screen opens.
  const [ids, setIds] = useState<string[] | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [listTick, setListTick] = useState(0);
  useEffect(() => {
    let alive = true;
    api<Page<ReviewItem>>(`/api/docintel/review/items?project_id=${encodeURIComponent(project.id)}&queue_id=${encodeURIComponent(queue.id)}&open_only=true&limit=500`)
      .then((p) => { if (alive) { setIds(p.items.map((i) => i.id)); setListError(null); } })
      .catch((e: unknown) => { if (alive) setListError(e instanceof Error ? e.message : "The items could not be loaded"); });
    return () => { alive = false; };
  }, [project.id, queue.id, listTick]);
  const order = useMemo(() => (ids && itemParam && !ids.includes(itemParam) ? [itemParam, ...ids] : ids), [ids, itemParam]);
  const [handled, setHandled] = useState<Set<string>>(new Set());
  const handledRef = useRef(handled);
  const markHandled = (fn: (s: Set<string>) => Set<string>) => { const n = fn(handledRef.current); handledRef.current = n; setHandled(n); };
  const currentId = itemParam ?? order?.find((id) => !handled.has(id)) ?? null;
  const index = order && currentId ? order.indexOf(currentId) : -1;

  const { detail, error: detailError, reload, apply } = useItemDetail(currentId);
  const item = detail?.item ?? null;
  const run = detail?.run ?? null;
  const canAct = canRun && !!item && isActive(item.status);
  const draft = item ? drafts.get(item.id) : null;
  const dirty = isDirty(draft ?? undefined);

  const rows = useMemo(() => (item ? fieldRows(item, run) : []), [item, run]);
  const original = useMemo(() => proposedValues(rows), [rows]);
  const proposed = useMemo(() => (item ? proposedLabels(item, run) : []), [item, run]);
  const originalLabels = useMemo(() => proposed.map((p) => p.label), [proposed]);
  const taxonomyRef: ConfigRef | null = run?.classification?.taxonomy_ref ?? run?.versions.taxonomy_ref ?? project.settings.default_taxonomy ?? null;
  // On a resolved item only the fields the reviewer changed count as edited; the others stand as proposed.
  const resolvedAll = item?.resolved && typeof item.resolved.fields === "object" && item.resolved.fields !== null ? (item.resolved.fields as Record<string, unknown>) : {};
  const correctedNames = Array.isArray(item?.resolved?.corrected_fields) ? (item.resolved.corrected_fields as string[]) : [];
  const resolvedFields = Object.fromEntries(Object.entries(resolvedAll).filter(([name]) => correctedNames.includes(name)));

  const [tab, setTab] = useState<PanelTab>("review");
  const [focused, setFocused] = useState<string | null>(null);
  const [help, setHelp] = useState(false);
  const [rejecting, setRejecting] = useState(false);
  const [escalating, setEscalating] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [live, setLive] = useState("");
  const busyRef = useRef(false);
  const shownAt = useRef(Date.now());
  const submitted = useRef(new Map<string, Draft>());
  const panelRef = useRef<HTMLDivElement>(null);
  const composerRef = useRef<HTMLTextAreaElement>(null);

  const go = useCallback((id: string) => router.replace(`${base}?mode=review&item=${encodeURIComponent(id)}`, { scroll: false }), [router, base]);
  const nextUnhandled = (from: string, done: Set<string>): string | null => {
    if (!order) return null;
    const at = order.indexOf(from);
    for (let k = 1; k <= order.length; k++) {
      const id = order[(at + k) % order.length];
      if (id !== from && !done.has(id)) return id;
    }
    return null;
  };
  const announce = (text: string) => setLive(text);

  // A new item: the clock starts, the field selection resets and the focus moves to the panel so shortcuts keep working.
  const itemId = item?.id;
  const [seenId, setSeenId] = useState(itemId);
  if (seenId !== itemId) {
    setSeenId(itemId);
    setFocused(null);
    setTab("review");
  }
  useEffect(() => {
    shownAt.current = Date.now();
    panelRef.current?.focus({ preventScroll: true });
  }, [itemId]);

  const conflict = () => {
    reload();
    const id = currentId;
    const status = id ? api<ReviewItemDetail>(`/api/docintel/review/items/${encodeURIComponent(id)}`).then((d) => d.item.status).catch(() => null) : Promise.resolve(null);
    void status.then((s) => {
      const text = s !== null && !isActive(s)
        ? `Someone else already set this item to ${s}. It was refreshed. Your corrections are kept: reopen the item to use them again.`
        : "Someone changed this item first. It was refreshed and your corrections are still here.";
      toast.warning(text);
      announce(text);
    });
  };
  /** Runs a request; a stale version (409) refreshes the item and keeps the drafts, any other failure is a toast. */
  async function guarded<T>(fn: () => Promise<T>): Promise<T | null> {
    try { return await fn(); }
    catch (e) {
      if (e instanceof ApiError && e.status === 409) conflict();
      else toast.error(e);
      return null;
    }
  }
  const postAction = (it: ReviewItem, body: Body) => guarded(() => send<ReviewItem>("POST", `/api/docintel/review/items/${encodeURIComponent(it.id)}/actions`, { ...body, expected_version: it.version }, true));

  /** A decision: sends it, counts it, offers Undo and moves on to the next open item. */
  async function decide(outcome: Outcome, body: Body, past: string) {
    if (!item || !canAct || busyRef.current) return;
    busyRef.current = true;
    setBusy(outcome);
    const it = item;
    const sent = drafts.get(it.id);
    const updated = await postAction(it, body);
    if (updated) {
      session.record(outcome, { ms: Date.now() - shownAt.current, labels: sent.labels ? 1 : 0, fields: Object.keys(sent.fields).length });
      submitted.current.set(it.id, drafts.take(it.id));
      const done = new Set(handledRef.current).add(it.id);
      markHandled(() => done);
      setRejecting(false);
      setEscalating(false);
      const next = nextUnhandled(it.id, done);
      const title = itemTitle(it);
      announce(`${past} ${title}. ${next && order ? `Item ${order.indexOf(next) + 1} of ${order.length}.` : "No items are left in this session."}`);
      toast.success(`${past} ${title}`, { action: { label: "Undo", onClick: () => { void reopen(it.id, updated.version, outcome); } }, duration: 9000 });
      if (next) go(next);
      else router.replace(`${base}?mode=review`, { scroll: false });
    }
    busyRef.current = false;
    setBusy(null);
  }

  /** Takes a decision back (the Undo of the toast and the Reopen button): the item is open again and its typed corrections return. */
  async function reopen(id: string, version: number, outcome: Outcome | null) {
    if (busyRef.current) { toast.info("Another action is running. Try again in a moment."); return; }
    busyRef.current = true;
    setBusy("reopen");
    const updated = await guarded(() => send<ReviewItem>("POST", `/api/docintel/review/items/${encodeURIComponent(id)}/actions`, { action: "reopen", expected_version: version } satisfies ReviewActionIn, true));
    if (updated) {
      if (outcome && handledRef.current.has(id)) session.revert(outcome);
      markHandled((h) => { const n = new Set(h); n.delete(id); return n; });
      const back = submitted.current.get(id);
      if (back) { drafts.restore(id, back); submitted.current.delete(id); }
      toast.success("The item is open again");
      announce("The item is open again.");
      if (currentId === id) { apply(updated); reload(); } else go(id);
    }
    busyRef.current = false;
    setBusy(null);
  }

  async function quick(run: (it: ReviewItem) => Promise<ReviewItem | null>, ok: string): Promise<boolean> {
    if (!item || busyRef.current) return false;
    busyRef.current = true;
    setBusy("quick");
    try {
      const updated = await run(item);
      if (!updated) return false;
      apply(updated);
      reload();
      toast.success(ok);
      announce(ok);
      return true;
    } finally {
      busyRef.current = false;
      setBusy(null);
    }
  }
  const claim = () => quick((it) => guarded(() => send<ReviewItem>("POST", `/api/docintel/review/items/${encodeURIComponent(it.id)}/claim`, { expected_version: it.version }, true)), "You claimed this item");
  const assign = (username: string) => quick((it) => postAction(it, { action: "assign", assignee: username }), `Assigned to ${userName(username)}`);
  const comment = (text: string) => quick((it) => postAction(it, { action: "comment", comment: text }), "Comment added");

  const accept = () => {
    if (dirty) { toast.info("You have corrections that are not sent. Submit them with Enter, or discard them first."); announce("Corrections are pending. Submit or discard them before accepting."); return; }
    void decide("accepted", { action: "accept" }, "Accepted");
  };
  const submitCorrection = () => {
    if (!item || !canAct) return;
    const d = drafts.get(item.id);
    if (!isDirty(d)) { announce("Nothing to submit. Edit a field or the label first, or accept the proposal."); toast.info("Nothing to submit yet. Edit a field or the label, or accept the proposal."); return; }
    const hasFields = Object.keys(d.fields).length > 0;
    void decide("corrected", hasFields ? { action: "correct_value", corrections: d.fields, ...(d.labels ? { labels: d.labels } : {}) } : { action: "correct_label", labels: d.labels }, "Corrected");
  };
  const skip = () => {
    if (!item) return;
    const next = nextUnhandled(item.id, handledRef.current);
    session.skip();
    if (next && order) { announce(`Skipped. Item ${order.indexOf(next) + 1} of ${order.length}.`); go(next); }
    else announce("No other items are left to review.");
  };
  const step = (dir: 1 | -1) => {
    if (!order || index < 0) return;
    const id = order[index + dir];
    if (id) { announce(`Item ${index + dir + 1} of ${order.length}.`); go(id); }
  };
  const moveField = (dir: 1 | -1) => {
    if (rows.length === 0) return;
    const at = focused ? rows.findIndex((r) => r.name === focused) : -1;
    const name = rows[(at + dir + rows.length) % rows.length].name;
    setTab("review");
    setFocused(name);
    setTimeout(() => panelRef.current?.querySelector<HTMLElement>(`[data-field-value="${CSS.escape(name)}"]`)?.focus(), 0);
  };
  const undoEdit = () => {
    if (!item) return;
    const said = drafts.undo(item.id);
    announce(said ?? "No edit to undo.");
  };
  const setField = (name: string, value: unknown) => { if (item) drafts.setField(item.id, name, value, original[name]); };
  const fromViewer = (name: string, value: unknown) => {
    if (canAct) setField(name, value);
    else toast.info("This item is not open for editing. Reopen it first.");
  };

  const onKey = (e: KeyboardEvent) => {
    if (e.defaultPrevented || e.isComposing || e.altKey) return;
    if (document.querySelector('[role="dialog"][aria-modal="true"]') || isTyping(e.target)) return;
    const key = e.key.length === 1 ? e.key.toLowerCase() : e.key;
    if (key === "?") { e.preventDefault(); setHelp((h) => !h); return; }
    if (document.querySelector("[data-ls-popover]")) return;
    if (e.metaKey || e.ctrlKey) {
      if (key === "z" && !e.shiftKey) { e.preventDefault(); undoEdit(); }
      else if (key === "Enter") { e.preventDefault(); submitCorrection(); }
      return;
    }
    if (key === "Enter") {
      if ((e.target as HTMLElement).closest("button, a, [role=option], [role=menuitem], [role=tab]")) return;
      e.preventDefault();
      submitCorrection();
    } else if (key === "a") { e.preventDefault(); accept(); }
    else if (key === "r") { e.preventDefault(); if (canAct) setRejecting(true); }
    else if (key === "e") { e.preventDefault(); if (canAct) setEscalating(true); }
    else if (key === "s") { e.preventDefault(); skip(); }
    else if (key === "c") { e.preventDefault(); if (canAct) void claim(); }
    else if (key === "j" || key === "]") { e.preventDefault(); step(1); }
    else if (key === "k" || key === "[") { e.preventDefault(); step(-1); }
    else if (key === "n") { e.preventDefault(); moveField(1); }
    else if (key === "p") { e.preventDefault(); moveField(-1); }
    else if (key === "l") {
      e.preventDefault();
      setTab("review");
      setTimeout(() => panelRef.current?.querySelector<HTMLElement>("[data-label-control] button, [data-label-control] input")?.focus(), 0);
    } else if (key === "m") {
      e.preventDefault();
      setTab("activity");
      setTimeout(() => composerRef.current?.focus(), 0);
    }
  };
  const keys = useRef(onKey);
  useEffect(() => { keys.current = onKey; });
  useEffect(() => {
    const h = (e: KeyboardEvent) => keys.current(e);
    document.addEventListener("keydown", h);
    return () => document.removeEventListener("keydown", h);
  }, []);

  // ------------------------------------------------------------ render
  const stats = session.stats;
  const avg = stats.timed > 0 ? fmtSeconds(stats.totalMs / stats.timed) : null;
  const total = order?.length ?? 0;

  if (listError && !order) {
    return <div className="p-4"><LoadError title="The items to review could not be loaded" message={listError} onRetry={() => setListTick((t) => t + 1)} /></div>;
  }
  if (!order) return <div className="p-4"><Skeleton className="h-[calc(100vh-120px)] rounded-xl" /></div>;

  const trainingLine = (
    <span>
      Corrections feed training: <strong className="font-semibold">{stats.labels}</strong> {stats.labels === 1 ? "label" : "labels"}, <strong className="font-semibold">{stats.fieldCorrections}</strong> field {stats.fieldCorrections === 1 ? "correction" : "corrections"} this session.
      {taxonomyRef && <> <Link href={`${projectHref(project.id, "taxonomies", taxonomyRef.id)}?tab=model`} className="text-[var(--link)] hover:underline">See the classifier model</Link></>}
    </span>
  );
  const statsLine = (
    <span className="tabular-nums">
      Accepted {stats.accepted} · Corrected {stats.corrected} · Rejected {stats.rejected} · Escalated {stats.escalated} · Skipped {stats.skipped}{avg ? ` · ${avg} per item` : ""}
    </span>
  );

  if (!currentId) {
    return (
      <div className="flex h-[calc(100vh-52px)] flex-col items-center justify-center gap-3 p-6">
        <EmptyState art="list" title={stats.timed > 0 ? "You reviewed everything that was waiting" : "Nothing is waiting in this queue"}
          description={<div className="flex flex-col gap-1"><span>{statsLine}</span>{stats.timed > 0 && trainingLine}</div>}
          action={<div className="flex gap-2"><Button onClick={() => setListTick((t) => t + 1)}>Check for new items</Button><Button variant="primary" icon={<ArrowLeft />} onClick={onExit}>Back to the queue</Button></div>} />
        <div role="status" aria-live="polite" className="sr-only">{live}</div>
      </div>
    );
  }

  const progress = total > 0 ? (handled.size / total) * 100 : 0;
  return (
    <div className="flex h-[calc(100vh-52px)] min-h-[560px] flex-col">
      <div role="status" aria-live="polite" className="sr-only">{live}</div>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-[var(--divider)] px-3 py-2">
        <Button size="sm" icon={<ArrowLeft />} onClick={onExit}>Exit review</Button>
        <div className="min-w-0">
          <div className="truncate font-medium" title={queue.name}>{queue.name}</div>
          <div className="text-[12px] text-[var(--muted)]">{queue.sla_hours ? `SLA ${queue.sla_hours} h` : "No SLA"}</div>
        </div>
        <div className="flex min-w-[180px] flex-1 items-center gap-2">
          <IconButton label="Previous item (K)" icon={<ChevronLeft />} size="sm" disabled={index <= 0} onClick={() => step(-1)} />
          <div className="min-w-0 flex-1">
            <div className="text-[12px] tabular-nums" aria-hidden>Item {index + 1} of {total} · {handled.size} done</div>
            <div role="progressbar" aria-label="Items done in this session" aria-valuemin={0} aria-valuemax={total} aria-valuenow={handled.size} className="mt-1 h-1.5 overflow-hidden rounded-full bg-[var(--surface-4)]">
              <div className="h-full rounded-full bg-[var(--ok)] transition-[width]" style={{ width: `${progress}%` }} />
            </div>
          </div>
          <IconButton label="Next item (J)" icon={<ChevronRight />} size="sm" disabled={index < 0 || index >= total - 1} onClick={() => step(1)} />
        </div>
        <LearnMore doc="docintel" anchor="review-queues" />
        <KeyboardHelp open={help} onOpenChange={setHelp} />
      </div>

      <div className="flex min-h-0 flex-1 flex-col overflow-auto lg:flex-row lg:overflow-hidden">
        <div className="h-[460px] min-w-0 shrink-0 border-b border-[var(--divider)] lg:h-auto lg:flex-1 lg:shrink lg:border-b-0 lg:border-r">
          {item && item.document_id ? (
            <DocumentViewer key={item.id} documentId={item.document_id} projectId={project.id} runId={item.run_id} mode="inline" edits={canAct ? draft?.fields : resolvedFields}
              onFieldEdit={fromViewer} focusField={focused} onFocusField={setFocused} />
          ) : item ? (
            <EmptyState compact art="folder" title="This item has no document" description="The document was removed after the item was created. The proposal is still on the right." />
          ) : detailError ? null : <Skeleton className="m-3 h-[90%] rounded-xl" />}
        </div>
        <div ref={panelRef} tabIndex={-1} aria-label="Review panel" className="flex min-h-[420px] w-full shrink-0 flex-col outline-none lg:min-h-0 lg:w-[400px] xl:w-[440px]">
          {detailError && !item ? (
            <div className="p-3"><LoadError compact title="This item could not be loaded" message={detailError} onRetry={reload}
              /><div className="mt-2 flex justify-center"><Button onClick={skip}>Skip it</Button></div></div>
          ) : !item ? (
            <div className="flex flex-col gap-3 p-3" role="status" aria-label="Loading item"><Skeleton className="h-6 w-2/3" /><Skeleton className="h-16" /><Skeleton className="h-24" /><Skeleton className="h-24" /></div>
          ) : (
            <>
              <Tabs value={tab} onChange={setTab} className="px-3 pt-2" tabs={[{ value: "review", label: "Review" }, { value: "activity", label: "Activity", count: detail?.actions.length }]} />
              <div className="min-h-0 flex-1 overflow-auto px-3 py-3">
                {tab === "review" ? (
                  <div className="flex flex-col gap-5">
                    <ItemHeader item={item} now={now} userName={userName} canAct={canRun} busy={busy !== null} onClaim={() => void claim()} onAssign={(u) => void assign(u)}
                      onReopen={() => void reopen(item.id, item.version, item.status === "accepted" || item.status === "corrected" || item.status === "rejected" ? item.status : null)} />
                    <section aria-labelledby="label-h" className="flex flex-col gap-2">
                      <h3 id="label-h" className="text-[13px] font-semibold">Label</h3>
                      <LabelPanel projectId={project.id} taxonomyRef={taxonomyRef} proposed={proposed} value={canAct ? draft?.labels ?? null : null} readOnly={!canAct}
                        onChange={(l) => drafts.setLabels(item.id, l, originalLabels)} />
                    </section>
                    <section aria-labelledby="fields-h" className="flex flex-col gap-2">
                      <h3 id="fields-h" className="text-[13px] font-semibold">Fields</h3>
                      <FieldsPanel rows={rows} original={original} edits={canAct ? draft?.fields ?? {} : resolvedFields} readOnly={!canAct} focused={focused} onFocus={setFocused}
                        onEdit={setField} onSubmit={submitCorrection} />
                    </section>
                  </div>
                ) : (
                  <ActivityPanel actions={detail?.actions ?? []} userName={userName} queueName={(id) => (id ? queues.find((q) => q.id === id)?.name ?? id : "-")} canComment={canRun}
                    composerRef={composerRef} onComment={comment} />
                )}
              </div>
            </>
          )}
        </div>
      </div>

      <div className="border-t border-[var(--divider)] bg-[var(--surface-1)] px-3 py-2">
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="primary" icon={<Check />} disabled={!canAct || busy !== null} loading={busy === "accepted"} onClick={accept}
            title={dirty ? "Submit or discard your corrections first" : undefined}>Accept <Kbd>A</Kbd></Button>
          <Button icon={<Send />} disabled={!canAct || !dirty || busy !== null} loading={busy === "corrected"} onClick={submitCorrection}>Correct and submit <Kbd>Enter</Kbd></Button>
          <Button variant="danger" icon={<Ban />} disabled={!canAct || busy !== null} onClick={() => setRejecting(true)}>Reject <Kbd>R</Kbd></Button>
          <Button icon={<CornerUpRight />} disabled={!canAct || busy !== null} onClick={() => setEscalating(true)}>Escalate <Kbd>E</Kbd></Button>
          <Button icon={<SkipForward />} disabled={!item || busy !== null} onClick={skip}>Skip <Kbd>S</Kbd></Button>
          <span className="ml-auto flex items-center gap-1">
            {dirty && <span className="mr-1 text-[12px] text-[var(--muted)]">{Object.keys(draft?.fields ?? {}).length} field{Object.keys(draft?.fields ?? {}).length === 1 ? "" : "s"}{draft?.labels ? ", label" : ""} edited</span>}
            <IconButton label="Undo the last edit (Ctrl Z)" icon={<Undo2 />} size="sm" disabled={!draft || draft.steps.length === 0} onClick={undoEdit} />
            <IconButton label="Discard all edits of this item" icon={<Eraser />} size="sm" disabled={!dirty} onClick={() => { if (item) { drafts.discard(item.id); announce("Edits discarded."); } }} />
          </span>
        </div>
        <div className="mt-1.5 flex flex-wrap items-center gap-x-4 gap-y-0.5 text-[12px] text-[var(--muted)]">{statsLine}{trainingLine}</div>
      </div>

      {rejecting && item && <RejectDialog title={itemTitle(item)} onClose={() => setRejecting(false)} onConfirm={(reason) => decide("rejected", { action: "reject", comment: reason }, "Rejected")} />}
      {escalating && item && (
        <EscalateDialog title={itemTitle(item)} queues={queues.filter((q) => q.id !== queue.id)} defaultQueue={queue.escalation_queue}
          onClose={() => setEscalating(false)}
          onConfirm={(t) => decide("escalated", { action: "escalate", queue_id: t.queue_id, assignee: t.assignee, comment: t.comment }, "Escalated")} />
      )}
    </div>
  );
}
