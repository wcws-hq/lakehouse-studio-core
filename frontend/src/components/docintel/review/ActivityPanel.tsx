// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type KeyboardEvent, type RefObject } from "react";
import { Send } from "lucide-react";
import { Button, TextArea } from "@/components/shell";
import { fmtAgo } from "../ui";
import type { ReviewActionRecord } from "../types";
import { Avatar } from "./shared";

const text = (v: unknown): string | null => (typeof v === "string" && v.trim() !== "" ? v : null);

/** One line that says what an action did. The payload keys follow the review service: corrections, labels, assignee, queue_id, comment. */
function describe(a: ReviewActionRecord, queueName: (id: string | null) => string, userName: (u: string | null) => string): string {
  const p = a.payload;
  const corrections = typeof p.corrections === "object" && p.corrections !== null ? Object.keys(p.corrections) : typeof p.field === "string" ? [p.field] : [];
  const labels = Array.isArray(p.labels) ? p.labels.filter((l): l is string => typeof l === "string") : [];
  switch (a.action) {
    case "accept": return "accepted the proposal";
    case "correct_value": return corrections.length > 0 ? `corrected ${corrections.join(", ")}${labels.length > 0 ? ` and the label to ${labels.join(", ")}` : ""}` : "corrected values";
    case "correct_label": return `changed the label to ${labels.join(", ") || "another label"}`;
    case "reject": return "rejected the item";
    case "escalate": return `escalated${text(p.queue_id) ? ` to ${queueName(text(p.queue_id))}` : ""}${text(p.assignee) ? ` and assigned ${userName(text(p.assignee))}` : ""}`;
    case "assign": return text(p.assignee) ? `assigned ${userName(text(p.assignee))}` : "unassigned the item";
    case "reopen": return "reopened the item";
    default: return a.action.replace(/_/g, " ");
  }
}

/** Comments (with the box to write one) and the history of everything that happened to the item. */
export function ActivityPanel({ actions, userName, queueName, canComment, composerRef, onComment }: {
  actions: ReviewActionRecord[]; userName: (u: string | null) => string; queueName: (id: string | null) => string; canComment: boolean;
  composerRef: RefObject<HTMLTextAreaElement | null>; onComment: (comment: string) => Promise<boolean>;
}) {
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const comments = actions.filter((a) => a.action === "comment");
  const history = actions.filter((a) => a.action !== "comment").slice().reverse();

  async function post() {
    const c = draft.trim();
    if (!c || busy) return;
    setBusy(true);
    if (await onComment(c)) setDraft("");
    setBusy(false);
  }
  const keys = (e: KeyboardEvent) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); void post(); } };

  return (
    <div className="flex flex-col gap-5">
      <section aria-labelledby="comments-h" className="flex flex-col gap-2">
        <h3 id="comments-h" className="text-[13px] font-semibold">Comments</h3>
        {comments.length === 0 && <p className="text-[var(--muted)]">No comments yet. Leave a note for the next reviewer.</p>}
        <ul className="flex flex-col gap-2.5">
          {comments.map((c) => (
            <li key={c.id} className="flex gap-2.5">
              <Avatar username={c.actor} name={userName(c.actor)} size={26} />
              <div className="min-w-0 flex-1 rounded-lg bg-[var(--surface-2)] px-3 py-2">
                <div className="flex items-baseline gap-2"><span className="truncate font-medium">{userName(c.actor)}</span><time dateTime={c.created_at} className="text-[12px] text-[var(--muted)]">{fmtAgo(Date.parse(c.created_at))}</time></div>
                <p className="mt-0.5 whitespace-pre-wrap break-words">{text(c.payload.comment) ?? ""}</p>
              </div>
            </li>
          ))}
        </ul>
        {canComment && (
          <div className="flex flex-col gap-1.5">
            <TextArea ref={composerRef} value={draft} onChange={(e) => setDraft(e.target.value)} onKeyDown={keys} rows={3} maxLength={2000} aria-label="Write a comment" placeholder="Write a comment. Ctrl or Cmd + Enter sends." />
            <Button size="sm" variant="primary" icon={<Send />} className="self-end" disabled={draft.trim() === ""} loading={busy} onClick={() => void post()}>Comment</Button>
          </div>
        )}
      </section>
      <section aria-labelledby="history-h" className="flex flex-col gap-2">
        <h3 id="history-h" className="text-[13px] font-semibold">History</h3>
        {history.length === 0 && <p className="text-[var(--muted)]">Nobody has acted on this item yet.</p>}
        <ol className="flex flex-col gap-2 border-l border-[var(--divider)] pl-3">
          {history.map((a) => (
            <li key={a.id} className="text-[13px]">
              <span className="font-medium">{userName(a.actor)}</span> {describe(a, queueName, userName)}
              {text(a.payload.comment) && a.action !== "comment" && <span className="block break-words text-[var(--muted)]">&ldquo;{text(a.payload.comment)}&rdquo;</span>}
              <time dateTime={a.created_at} className="block text-[12px] text-[var(--muted)]">{fmtAgo(Date.parse(a.created_at))}</time>
            </li>
          ))}
        </ol>
      </section>
    </div>
  );
}
