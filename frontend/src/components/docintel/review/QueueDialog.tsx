// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { X } from "lucide-react";
import { DirectoryPicker } from "@/components/directory/DirectoryPicker";
import { useDirectoryNames } from "@/components/directory/directory";
import { Button, Dialog, Field, IconButton, Input, Select, TextArea, toast } from "@/components/shell";
import { send } from "../api";
import type { Priority, QueueRecord } from "../types";
import { Avatar, PRIORITY_OPTIONS } from "./shared";

/** The assignees of a queue: a search box that finds people 2 or more characters at a time, and the people chosen so far. */
function PeoplePicker({ value, onChange }: { value: string[]; onChange: (v: string[]) => void }) {
  const nameOf = useDirectoryNames();
  return (
    <div className="flex flex-col gap-2">
      <DirectoryPicker kinds={["user"]} label="Find people to assign" placeholder="Type to find people"
        onPick={(e) => { if (e.username && !value.includes(e.username)) onChange([...value, e.username]); }} />
      <ul aria-label="Assignees" className="max-h-[168px] overflow-auto rounded border border-[var(--control-border)] bg-[var(--surface-1)] p-1">
        {value.length === 0 && <li className="px-2 py-2 text-[var(--muted)]">Nobody is assigned yet.</li>}
        {value.map((u) => (
          <li key={u} className="flex min-h-8 items-center gap-2.5 rounded px-2 py-1">
            <Avatar username={u} name={nameOf(u)} size={22} />
            <span className="min-w-0 flex-1 truncate">{nameOf(u)}</span>
            {nameOf(u) !== u && <span className="truncate text-[12px] text-[var(--muted)]">{u}</span>}
            <IconButton label={`Remove ${nameOf(u)}`} icon={<X />} onClick={() => onChange(value.filter((x) => x !== u))} />
          </li>
        ))}
      </ul>
      <div className="text-[12px] text-[var(--muted)]">{value.length === 0 ? "New items stay unassigned until someone claims them." : `${value.length} selected. New items rotate across them in turn.`}</div>
    </div>
  );
}

/** Creates or edits a review queue (POST or PUT /api/docintel/queues). */
export function QueueDialog({ projectId, queue, queues, onClose, onSaved }: {
  projectId: string; queue: QueueRecord | null; queues: QueueRecord[];
  onClose: () => void; onSaved: (q: QueueRecord) => void;
}) {
  const [name, setName] = useState(queue?.name ?? "");
  const [description, setDescription] = useState(queue?.description ?? "");
  const [sla, setSla] = useState(queue?.sla_hours ? String(queue.sla_hours) : "");
  const [priority, setPriority] = useState<Priority>((queue?.default_priority as Priority | undefined) ?? "normal");
  const [assignees, setAssignees] = useState<string[]>(queue?.assignees ?? []);
  const [escalation, setEscalation] = useState(queue?.escalation_queue ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const inflight = useRef(false); // a fast double click must not save twice

  const slaNumber = sla.trim() === "" ? null : Number(sla);
  const slaInvalid = slaNumber !== null && (!Number.isInteger(slaNumber) || slaNumber < 1 || slaNumber > 24 * 90);
  const nameInvalid = name.trim().length === 0 || name.trim().length > 80;
  const targets = queues.filter((q) => q.id !== queue?.id);

  async function save() {
    if (inflight.current || nameInvalid || slaInvalid) return;
    inflight.current = true;
    setBusy(true);
    setError(null);
    const body = { name: name.trim(), description: description.trim(), sla_hours: slaNumber, default_priority: priority, assignees, escalation_queue: escalation || null };
    try {
      const saved = queue
        ? await send<QueueRecord>("PUT", `/api/docintel/queues/${encodeURIComponent(queue.id)}`, body, true)
        : await send<QueueRecord>("POST", "/api/docintel/queues", { ...body, project_id: projectId }, true);
      toast.success(queue ? `Saved queue ${saved.name}` : `Created queue ${saved.name}`);
      onSaved(saved);
    } catch (e) {
      setError(e instanceof Error ? e.message : "The queue could not be saved.");
      setBusy(false);
      inflight.current = false;
    }
  }

  return (
    <Dialog title={queue ? `Edit queue ${queue.name}` : "New review queue"} onClose={() => { if (!busy) onClose(); }} width={560}
      description="A queue collects the documents a person has to look at. A policy rule or a low confidence sends them here."
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" loading={busy} disabled={nameInvalid || slaInvalid} onClick={save}>{queue ? "Save" : "Create queue"}</Button></>}>
      <div className="flex flex-col gap-3.5">
        <Field label="Name" required error={name.length > 80 ? "Use at most 80 characters." : undefined}>
          <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="Invoices to check" maxLength={90} invalid={name.length > 80} wrapperClassName="w-full" />
        </Field>
        <Field label="Description">
          <TextArea value={description} onChange={(e) => setDescription(e.target.value)} maxLength={500} rows={2} placeholder="What lands here and who looks at it" />
        </Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label="SLA in hours" hint="Items become overdue after this time. Empty: no deadline." error={slaInvalid ? "Enter a whole number from 1 to 2160." : undefined}>
            <Input value={sla} onChange={(e) => setSla(e.target.value)} inputMode="numeric" placeholder="No deadline" invalid={slaInvalid} wrapperClassName="w-full" />
          </Field>
          <div className="flex flex-col gap-1">
            <span className="font-medium">Default priority</span>
            <Select value={priority} onChange={setPriority} options={PRIORITY_OPTIONS} aria-label="Default priority" className="w-full" />
            <span className="text-[12px] text-[var(--muted)]">Priority of new items.</span>
          </div>
        </div>
        <div className="flex flex-col gap-1">
          <span className="font-medium">Escalation queue</span>
          <Select value={escalation} onChange={setEscalation} aria-label="Escalation queue" className="w-full"
            options={[{ value: "", label: "None" }, ...targets.map((q) => ({ value: q.id, label: q.name }))]} />
          <span className="text-[12px] text-[var(--muted)]">Where an item goes when a reviewer escalates it.</span>
        </div>
        <div className="flex flex-col gap-1">
          <span className="font-medium">Assignees</span>
          <PeoplePicker value={assignees} onChange={setAssignees} />
        </div>
        {error && <div role="alert" className="rounded-lg border border-[var(--accent-6-line)] bg-[var(--err-bg)] px-3 py-2 text-[var(--err)]">{error}</div>}
      </div>
    </Dialog>
  );
}
