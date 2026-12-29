// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Pin, Send } from "lucide-react";
import Link from "next/link";
import { useRef, useState } from "react";
import { Badge, Button, Table, TextArea, cx, toast, type Column } from "@/components/shell";
import { MANAGE_HINT, dx, newClientId, useBusy, userHref, type DiagAccess } from "./api";
import type { AffectedUser, AuditRow, HistoryEvent, IssueComment, OccurrenceSummary } from "./types";
import { GatedButton, Section, StatusCode, TraceId, When } from "./ui";

const COMMENT_MAX = 2000;

export function OccurrenceList({ items, selected, onSelect }: { items: OccurrenceSummary[]; selected: number | null; onSelect: (id: number) => void }) {
  return (
    <Section title="Occurrences" note="Newest first. Pick one to see its stack and context.">
      {items.length === 0 ? <p className="text-[var(--muted)]">No occurrences are retained for this issue.</p> : (
        <ul className="-mx-2 max-h-[420px] space-y-1 overflow-auto px-2 py-0.5">
          {items.map((o) => (
            <li key={o.id}>
              <button type="button" aria-pressed={o.id === selected} onClick={() => onSelect(o.id)}
                className={cx("w-full rounded-md border px-2.5 py-2 text-left text-[13px] hover:bg-[var(--hover)]", o.id === selected ? "border-[var(--accent-line)] bg-[var(--selected)]" : "border-[var(--divider)]")}>
                <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
                  {o.is_first && <Badge tone="violet" icon={<Pin />}>First seen</Badge>}
                  <When iso={o.ts} className="text-[var(--muted)]" />
                  {o.status !== null && <StatusCode status={o.status} />}
                  <span className="text-[12px] text-[var(--muted)]">{o.username ?? (o.user_id ? "someone" : "anonymous")}</span>
                  {o.release && <span className="text-[12px] text-[var(--muted)]">{o.release}</span>}
                </span>
                <span className="mt-1 block truncate text-[12px] text-[var(--muted)]" title={o.message}>{o.message}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </Section>
  );
}

export function AffectedUsers({ items, canOpen }: { items: AffectedUser[]; canOpen: boolean }) {
  const columns: Column<AffectedUser>[] = [
    { key: "user", header: "Person", cell: (u) => (canOpen ? <Link href={userHref(u.user_id)} className="text-[var(--link)] hover:underline">{u.username}</Link> : u.username) },
    { key: "count", header: "Events", width: "72px", align: "right", cell: (u) => <span className="tnum">{u.count.toLocaleString()}</span> },
    { key: "last", header: "Last seen", width: "120px", cell: (u) => <When iso={u.last_seen} /> },
  ];
  return (
    <Section title="Affected people" note={canOpen ? "Open one to see what they did." : "Names only: the user timeline needs diagnostics.users.read."}>
      <Table columns={columns} rows={items} rowKey={(u) => u.user_id} minWidth={320} maxHeight={260}
        empty={<p className="px-3 py-4 text-[var(--muted)]">No signed-in person is linked to this issue.</p>} />
    </Section>
  );
}

/** Comments with a form. One submit attempt keeps one client_id until it succeeds or the text changes, so pressing Send again after a failure stores the comment once. */
export function Comments({ issueId, comments, access, onAdded }: { issueId: number; comments: IssueComment[]; access: DiagAccess; onAdded: () => void }) {
  const [text, setText] = useState("");
  const attempt = useRef<{ id: string; text: string } | null>(null);
  const { busy, run } = useBusy();
  const body = text.trim();
  const send = () => run(async () => {
    if (!attempt.current || attempt.current.text !== body) attempt.current = { id: newClientId(), text: body };
    await dx.comment(issueId, body, attempt.current.id);
    attempt.current = null;
    setText("");
    toast.success("Comment added");
    onAdded();
  });
  return (
    <Section title="Comments" note={`${comments.length} ${comments.length === 1 ? "comment" : "comments"}`}>
      {comments.length === 0 ? <p className="mb-3 text-[var(--muted)]">No comments yet.</p> : (
        <ul className="mb-3 max-h-[320px] space-y-2.5 overflow-auto">
          {comments.map((c) => (
            <li key={c.id} className="rounded-md border border-[var(--divider)] px-3 py-2">
              <div className="flex items-baseline gap-2 text-[12px] text-[var(--muted)]"><span className="font-medium text-[var(--text)]">{c.author}</span><When iso={c.ts} /></div>
              <p className="mt-0.5 whitespace-pre-wrap break-words text-[13px]">{c.text}</p>
            </li>
          ))}
        </ul>
      )}
      <form onSubmit={(e) => { e.preventDefault(); if (body) void send(); }} className="space-y-2">
        <TextArea value={text} onChange={(e) => setText(e.target.value)} maxLength={COMMENT_MAX} rows={3} aria-label="New comment" placeholder="Add a note for whoever fixes this" disabled={!access.manage || busy} />
        <div className="flex items-center justify-between gap-2">
          <span className="text-[12px] text-[var(--muted)] tnum">{text.length} / {COMMENT_MAX}</span>
          <GatedButton allowed={access.manage} hint={MANAGE_HINT}>
            <Button type="submit" variant="primary" size="sm" icon={<Send />} loading={busy} disabled={!access.manage || !body}>Add comment</Button>
          </GatedButton>
        </div>
      </form>
    </Section>
  );
}

function historyText(h: HistoryEvent): string {
  const who = h.actor ?? "The system";
  switch (h.event) {
    case "status": return `${who} changed the status from ${h.from ?? "none"} to ${h.to ?? "none"}`;
    case "assign": return h.to ? `${who} assigned it to ${h.to}` : `${who} removed the assignee${h.from ? ` ${h.from}` : ""}`;
    case "fix_ref": return h.to ? `${who} set the fix reference to ${h.to}` : `${who} cleared the fix reference`;
    case "comment": return `${who} commented`;
    case "alert": return `An alert was sent${h.to ? `: ${h.to}` : ""}`;
    default: return `${who}: ${h.event}`;
  }
}

export function History({ items }: { items: HistoryEvent[] }) {
  return (
    <Section title="History">
      {items.length === 0 ? <p className="text-[var(--muted)]">Nothing has changed since it was first seen.</p> : (
        <ol className="space-y-2 border-l border-[var(--line)] pl-4">
          {items.map((h, i) => (
            <li key={i} className="relative text-[13px]">
              <span aria-hidden className="absolute -left-[21px] top-1.5 size-2 rounded-full bg-[var(--muted)]" />
              <span className="break-words">{historyText(h)}</span> <When iso={h.ts} className="text-[12px] text-[var(--muted)]" />
            </li>
          ))}
        </ol>
      )}
    </Section>
  );
}

const auditCols: Column<AuditRow>[] = [
  { key: "ts", header: "Time", width: "112px", cell: (a) => <When iso={a.ts} /> },
  { key: "actor", header: "Actor", width: "110px", cell: (a) => a.actor ?? "" },
  { key: "action", header: "Action", cell: (a) => <span className="mono text-[12px]" title={a.action}>{a.action}</span> },
  { key: "target", header: "Target", cell: (a) => <span title={a.target_id ?? ""}>{a.target_name ?? a.target_id ?? ""}</span> },
  { key: "outcome", header: "Outcome", width: "88px", cell: (a) => (a.outcome ? <Badge tone={a.outcome === "success" ? "ok" : "err"}>{a.outcome}</Badge> : null) },
  { key: "trace", header: "Trace", width: "126px", cell: (a) => <TraceId id={a.trace_id} /> },
];

export function RelatedAudit({ items }: { items: AuditRow[] }) {
  return (
    <Section title="Related audit rows" note="Audit entries that share a trace with these occurrences.">
      <Table columns={auditCols} rows={items} rowKey={(a) => String(a.id)} minWidth={640} empty={<p className="px-3 py-4 text-[var(--muted)]">No audit rows share a trace with this issue.</p>} />
    </Section>
  );
}
