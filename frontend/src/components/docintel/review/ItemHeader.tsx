// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { Clock, RotateCcw, UserCheck } from "lucide-react";
import { PersonSelect } from "@/components/directory/PersonSelect";
import { Button } from "@/components/shell";
import { projectHref } from "../ProjectShell";
import { Notice, StatusChip, whenShort } from "../ui";
import type { ReviewItem } from "../types";
import { Assignee, SlaChip, isActive, itemTitle } from "./shared";

/** The top of the review panel: what the item is, why it was flagged, its priority, deadline, owner and status. */
export function ItemHeader({ item, now, userName, canAct, busy, onClaim, onAssign, onReopen }: {
  item: ReviewItem; now: number; userName: (u: string | null) => string; canAct: boolean; busy: boolean;
  onClaim: () => void; onAssign: (username: string) => void; onReopen: () => void;
}) {
  const active = isActive(item.status);
  return (
    <header className="flex flex-col gap-2.5">
      <div className="flex items-start gap-2">
        <div className="min-w-0 flex-1">
          {item.document_id ? (
            <Link href={projectHref(item.project_id, "documents", item.document_id)} className="block truncate text-[15px] font-semibold hover:text-[var(--accent-text)]" title={itemTitle(item)}>{itemTitle(item)}</Link>
          ) : <span className="block truncate text-[15px] font-semibold">{itemTitle(item)}</span>}
        </div>
        <StatusChip status={item.status} />
      </div>
      <Notice tone={item.overdue ? "err" : "info"}>
        <span className="font-medium">Why this needs a look: </span>{item.reason || "No reason was recorded."}
      </Notice>
      <dl className="grid grid-cols-[auto_1fr] items-center gap-x-3 gap-y-1.5 text-[13px]">
        <dt className="text-[var(--muted)]">Priority</dt><dd><StatusChip status={item.priority} /></dd>
        <dt className="text-[var(--muted)]">Due</dt>
        <dd className="flex items-center gap-1.5"><Clock size={13} aria-hidden className="text-[var(--muted)]" />{active ? <SlaChip item={item} now={now} /> : <span className="text-[var(--muted)]">{item.resolved_at ? `Resolved ${whenShort(item.resolved_at)}` : "No deadline"}</span>}
          {active && !item.due_at && <span className="text-[var(--muted)]">No deadline</span>}</dd>
        <dt className="text-[var(--muted)]">Assignee</dt>
        <dd className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="min-w-0 max-w-[160px]"><Assignee username={item.assignee} name={userName} /></span>
          {active && canAct && (
            <>
              <Button size="sm" icon={<UserCheck />} disabled={busy} onClick={onClaim}>Claim <span className="text-[11px] text-[var(--muted)]">C</span></Button>
              <PersonSelect value="" onChange={(u) => { if (u) onAssign(u); }} label="Assign to" emptyLabel="Assign to" disabled={busy} className="w-[200px]" />
            </>
          )}
        </dd>
      </dl>
      {!active && (
        <Notice tone="info">
          <div className="flex flex-wrap items-center gap-2">
            <span>{item.resolved_by ? `Resolved as ${item.status} by ${userName(item.resolved_by)}.` : `This item is ${item.status}.`} It cannot be changed unless it is reopened.</span>
            {canAct && <Button size="sm" icon={<RotateCcw />} disabled={busy} onClick={onReopen}>Reopen</Button>}
          </div>
        </Notice>
      )}
    </header>
  );
}
