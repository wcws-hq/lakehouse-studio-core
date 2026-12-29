// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { api } from "@/app/lib";
import { ErrorBanner } from "@/components/admin/ui";
import { Card } from "@/components/ops/dashboard/ui";
import { Badge, Button, Chip, Dialog, EmptyState, Field, Table, TextArea, toast, type BadgeTone, type Column } from "@/components/shell";
import { GOV_BASE } from "../types";
import { PAGE_SIZE, REVIEW_STATUSES, type ReviewDecided, type ReviewItem, type ReviewPage, type ReviewStatus } from "./types";
import { DecisionBadge, LoadMore, Notice, fmtDateTime, useCursorList } from "./ui";

const COMMENT_MAX = 2000;
const STATUS_TONE: Record<ReviewStatus, BadgeTone> = { open: "warn", approved: "ok", rejected: "err", escalated: "info" };
const STATUS_LABEL: Record<ReviewStatus, string> = { open: "Open", approved: "Approved", rejected: "Rejected", escalated: "Escalated" };
const ACTIONS: { status: Exclude<ReviewStatus, "open">; label: string; variant: "primary" | "danger" | "default" }[] = [
  { status: "approved", label: "Approve", variant: "primary" },
  { status: "rejected", label: "Reject", variant: "danger" },
  { status: "escalated", label: "Escalate", variant: "default" },
];

/** The detail of one queue item and its three decisions. A decision in flight disables every button, so a double click sends one request; sending the
 * same decision again is harmless on the server too. */
function ReviewDialog({ item, onDecided, onClose }: { item: ReviewItem; onDecided: (r: ReviewDecided) => void; onClose: () => void }) {
  const [comment, setComment] = useState(item.comment ?? "");
  const [saving, setSaving] = useState<ReviewStatus | null>(null);
  const inflight = useRef(false);
  const blocked = item.decision === "blocked";

  async function decide(status: Exclude<ReviewStatus, "open">) {
    if (inflight.current) return;
    inflight.current = true;
    setSaving(status);
    try {
      const r = await api<ReviewDecided>(`/api/ai-governance/review/${encodeURIComponent(item.id)}/decide`, { method: "POST", body: JSON.stringify({ status, comment: comment.trim() }) });
      toast.success(!r.changed ? `Already ${STATUS_LABEL[r.status].toLowerCase()}, nothing changed` : r.exception_granted ? "Approved. The person can send this exact prompt once in the next 30 minutes" : `Marked ${STATUS_LABEL[r.status].toLowerCase()}`);
      onDecided(r);
      onClose();
    } catch {
      inflight.current = false; // the api helper already toasted the reason; the buttons come back so the decision can be retried
      setSaving(null);
    }
  }

  return (
    <Dialog title="Review a flagged prompt" width={600} onClose={saving ? () => undefined : onClose} dismissOnBackdrop={!saving}
      footer={<><Button onClick={onClose} disabled={!!saving}>Close</Button>{ACTIONS.map((a) => (
        <Button key={a.status} variant={a.variant} loading={saving === a.status} disabled={!!saving} onClick={() => void decide(a.status)}>{a.label}</Button>
      ))}</>}>
      <div className="flex flex-col gap-3">
        <dl className="grid grid-cols-[120px_1fr] gap-x-2 gap-y-1.5 text-[13px]">
          <dt className="text-[var(--muted)]">Status</dt><dd><Badge tone={STATUS_TONE[item.status]} dot>{STATUS_LABEL[item.status]}</Badge></dd>
          <dt className="text-[var(--muted)]">Guard decision</dt><dd><DecisionBadge decision={item.decision} /></dd>
          <dt className="text-[var(--muted)]">Person</dt><dd>{item.username || item.user || "n/a"}</dd>
          <dt className="text-[var(--muted)]">Template</dt><dd>{item.template || "n/a"}</dd>
          <dt className="text-[var(--muted)]">Flagged</dt><dd>{fmtDateTime(item.created_at)}</dd>
          <dt className="text-[var(--muted)]">Reasons</dt>
          <dd>{item.reasons.length ? <ul className="list-disc pl-4">{item.reasons.map((r) => <li key={r}>{r}</li>)}</ul> : "None recorded"}</dd>
          {item.decided_at && <><dt className="text-[var(--muted)]">Last decision</dt><dd>{item.reviewer ?? "n/a"}, {fmtDateTime(item.decided_at)}</dd></>}
        </dl>
        <Notice title="Prompt text is not shown here">The prompt is sealed. This review works from the reasons and the template. Reading the text needs a legal access grant, which is audited.</Notice>
        {blocked && (
          <Notice tone="warn" title="Approving a blocked prompt grants a one-time exception">
            The same person can send this exact prompt once within 30 minutes and it will pass the guard. Any other prompt is still checked. Rejecting or escalating changes nothing for the person, and moving an approved item to another status withdraws an exception that was not used yet.
          </Notice>
        )}
        <Field label="Comment" hint={`Optional, up to ${COMMENT_MAX} characters. Kept with the decision.`}>
          <TextArea value={comment} maxLength={COMMENT_MAX} rows={3} disabled={!!saving} onChange={(e) => setComment(e.target.value)} aria-label="Comment" />
        </Field>
      </div>
    </Dialog>
  );
}

const COLUMNS: Column<ReviewItem>[] = [
  { key: "created_at", header: "Flagged", width: "170px", cell: (r) => <span className="tnum">{fmtDateTime(r.created_at)}</span> },
  { key: "decision", header: "Guard decision", width: "150px", cell: (r) => <DecisionBadge decision={r.decision} /> },
  { key: "user", header: "Person", width: "140px", cell: (r) => <span className="truncate">{r.username || r.user}</span> },
  { key: "template", header: "Template", cell: (r) => <span className="truncate">{r.template}</span> },
  { key: "reasons", header: "Reasons", cell: (r) => <span className="truncate">{r.reasons.join(", ") || "n/a"}</span> },
  { key: "status", header: "Status", width: "120px", cell: (r) => <Badge tone={STATUS_TONE[r.status]} dot>{STATUS_LABEL[r.status]}</Badge> },
];

/** Queue of flagged or blocked prompts with a status filter and a decision dialog. */
export default function ReviewTab() {
  const [status, setStatus] = useState<ReviewStatus>("open");
  const [selected, setSelected] = useState<ReviewItem | null>(null);
  const url = `/api/ai-governance/review?status=${status}&limit=${PAGE_SIZE}`;
  const list = useCursorList<ReviewItem, Pick<ReviewPage, "counts">>(url);
  const counts = list.extra?.counts ?? null;

  return (
    <div className="flex flex-col gap-4">
      <Notice title="What review does">
        When a template sends flagged prompts to review, each blocked or flagged call lands here. Approving a blocked prompt lets that person send the same prompt once within 30 minutes. Every decision is audited.
        {" "}Templates are managed under <a className="text-[var(--link)] hover:underline" href={`${GOV_BASE}/templates`}>Templates</a>.
      </Notice>
      <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Status">
        {REVIEW_STATUSES.map((s) => <Chip key={s} selected={s === status} onClick={() => setStatus(s)}>{STATUS_LABEL[s]}{counts ? ` (${counts[s].toLocaleString()})` : ""}</Chip>)}
      </div>
      {list.error && <ErrorBanner>{list.error}</ErrorBanner>}
      <Card title="Queue" note="Newest first. Select a row to read the reasons and decide.">
        <Table<ReviewItem> columns={COLUMNS} rows={list.items} rowKey={(r) => r.id} loading={list.loading} minWidth={860} onRowClick={setSelected}
          empty={<EmptyState compact title={status === "open" ? "Nothing waits for review" : `No ${STATUS_LABEL[status].toLowerCase()} items`}
            description={status === "open" ? "Flagged and blocked prompts appear here when the active template sends them to review." : undefined} />} />
        <LoadMore hasMore={list.hasMore} loading={list.loadingMore} onMore={() => void list.more()} />
      </Card>
      {selected && <ReviewDialog item={selected} onDecided={list.reload} onClose={() => setSelected(null)} />}
    </div>
  );
}
