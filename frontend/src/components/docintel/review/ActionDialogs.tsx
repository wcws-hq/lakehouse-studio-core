// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type KeyboardEvent } from "react";
import { PersonSelect } from "@/components/directory/PersonSelect";
import { Button, Dialog, Field, Select, TextArea } from "@/components/shell";
import type { QueueRecord } from "../types";

const submitOnMod = (go: () => void) => (e: KeyboardEvent) => {
  if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); go(); }
};

/** Rejecting needs a reason: it is kept in the history and tells the team why the document cannot be used. */
export function RejectDialog({ title, onConfirm, onClose }: { title: string; onConfirm: (reason: string) => Promise<void>; onClose: () => void }) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const valid = reason.trim().length > 0;
  async function go() {
    if (!valid || busy) return;
    setBusy(true);
    try { await onConfirm(reason.trim()); } finally { setBusy(false); }
  }
  return (
    <Dialog title={`Reject ${title}`} onClose={() => { if (!busy) onClose(); }} width={460} description="The item is closed as rejected. Say why, so the next person understands."
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="danger" loading={busy} disabled={!valid} onClick={() => void go()}>Reject</Button></>}>
      <Field label="Reason" required>
        <TextArea value={reason} onChange={(e) => setReason(e.target.value)} onKeyDown={submitOnMod(() => void go())} rows={4} maxLength={2000} placeholder="For example: the scan is unreadable, or this is not an invoice" />
      </Field>
    </Dialog>
  );
}

/** Escalating hands the item to another queue or person. The queue the current one escalates to is preselected. */
export function EscalateDialog({ title, queues, defaultQueue, onConfirm, onClose }: {
  title: string; queues: QueueRecord[]; defaultQueue: string | null;
  onConfirm: (target: { queue_id: string | null; assignee: string | null; comment: string }) => Promise<void>; onClose: () => void;
}) {
  const [queue, setQueue] = useState(queues.some((q) => q.id === defaultQueue) ? defaultQueue ?? "" : "");
  const [assignee, setAssignee] = useState("");
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const valid = queue !== "" || assignee !== "";
  async function go() {
    if (!valid || busy) return;
    setBusy(true);
    try { await onConfirm({ queue_id: queue || null, assignee: assignee || null, comment: comment.trim() }); } finally { setBusy(false); }
  }
  return (
    <Dialog title={`Escalate ${title}`} onClose={() => { if (!busy) onClose(); }} width={480} description="Hand this item to another queue, a person, or both."
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" loading={busy} disabled={!valid} onClick={() => void go()}>Escalate</Button></>}>
      <div className="flex flex-col gap-3.5">
        <div className="flex flex-col gap-1">
          <span className="font-medium">Queue</span>
          <Select value={queue} onChange={setQueue} aria-label="Escalate to queue" className="w-full"
            options={[{ value: "", label: "Stay in this queue" }, ...queues.map((q) => ({ value: q.id, label: q.name }))]} />
        </div>
        <div className="flex flex-col gap-1">
          <span className="font-medium">Person</span>
          <PersonSelect value={assignee} onChange={setAssignee} label="Escalate to person" emptyLabel="Nobody in particular" className="w-full" />
        </div>
        {!valid && <p className="text-[12px] text-[var(--muted)]">Choose a queue or a person.</p>}
        <Field label="Note">
          <TextArea value={comment} onChange={(e) => setComment(e.target.value)} onKeyDown={submitOnMod(() => void go())} rows={3} maxLength={2000} placeholder="What does the next person need to know?" />
        </Field>
      </div>
    </Dialog>
  );
}
