// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import Link from "next/link";
import { Ban, ChevronDown, ChevronUp, CircleAlert, CircleCheck, Clock, ListChecks, RotateCw, X } from "lucide-react";
import { Button, IconButton, Spinner, cx } from "@/components/shell";
import { projectHref } from "../ProjectShell";
import { Card, fmtBytes, statusLabel } from "../ui";
import type { DocumentRow } from "../types";
import type { UploadItem, UploadState } from "./useUploads";

const STATE_TEXT: Record<UploadState, string> = { queued: "Waiting", uploading: "Uploading", uploaded: "Uploaded", failed: "Failed", canceled: "Canceled" };

function StateIcon({ state }: { state: UploadState }) {
  switch (state) {
    case "uploading": return <Spinner size={14} />;
    case "uploaded": return <CircleCheck size={16} className="text-[var(--ok)]" />;
    case "failed": return <CircleAlert size={16} className="text-[var(--err)]" />;
    case "canceled": return <Ban size={16} className="text-[var(--muted)]" />;
    default: return <Clock size={16} className="text-[var(--muted)]" />;
  }
}

/** The processing step of an uploaded item, read from the live document list when the document is on screen. */
function processText(item: UploadItem, row: DocumentRow | undefined): string | null {
  if (item.process === "failed") return `Processing could not start: ${item.processError}`;
  if (item.process !== "started") return null;
  const latest = row?.latest;
  if (!latest || latest.run_id !== item.runId) return "Processing queued";
  if (latest.status === "queued") return "Processing queued";
  if (latest.status === "running") return "Processing";
  return `Processed: ${statusLabel(latest.status).toLowerCase()}`;
}

function QueueRow({ item, projectId, row, onCancel, onRetry, onRemove }: {
  item: UploadItem; projectId: string; row: DocumentRow | undefined; onCancel: () => void; onRetry: () => void; onRemove: () => void;
}) {
  const step = item.state === "uploaded" ? processText(item, row) : null;
  const note = item.error
    ?? (item.state === "uploaded" && item.duplicate ? "Identical content is already in this project; nothing new was stored." : null)
    ?? step;
  const noteTone = item.state === "failed" || item.process === "failed" ? "text-[var(--err)]" : "text-[var(--muted)]";
  const canRetry = (item.state === "failed" && item.retryable) || item.state === "canceled";
  return (
    <li className="flex items-center gap-3 border-t border-[var(--divider)] px-4 py-2 first:border-t-0">
      <span className="flex size-5 shrink-0 items-center justify-center" title={STATE_TEXT[item.state]}><StateIcon state={item.state} /></span>
      <div className="min-w-0 flex-1">
        <div className="flex min-w-0 items-baseline gap-2">
          {item.document ? (
            <Link href={projectHref(projectId, "documents", item.document.id)} className="truncate font-medium text-[var(--link)] hover:underline" title={item.name}>{item.name}</Link>
          ) : <span className="truncate font-medium" title={item.name}>{item.name}</span>}
          {item.size !== null && <span className="shrink-0 text-[12px] tabular-nums text-[var(--muted)]">{fmtBytes(item.size)}</span>}
        </div>
        {note ? <div className={cx("truncate text-[12px]", noteTone)} title={note}>{note}</div> : (
          <div className="text-[12px] text-[var(--muted)]">{item.task.kind === "volume" ? "From a volume" : item.task.kind === "url" ? "From a URL" : STATE_TEXT[item.state]}{item.state === "uploading" ? "..." : ""}</div>
        )}
      </div>
      <div className="flex shrink-0 items-center gap-0.5">
        {(item.state === "queued" || item.state === "uploading") && <IconButton size="sm" label={`Cancel ${item.name}`} icon={<X />} onClick={onCancel} />}
        {canRetry && <IconButton size="sm" label={`Try ${item.name} again`} icon={<RotateCw />} onClick={onRetry} />}
        {item.state !== "queued" && item.state !== "uploading" && <IconButton size="sm" label={`Remove ${item.name} from the list`} icon={<X />} onClick={onRemove} />}
      </div>
    </li>
  );
}

/** The dockable list of everything being added: state per item, cancel, retry, and the live processing step once an item is stored. */
export function UploadQueue({ items, projectId, rowsById, busy, onCancel, onCancelAll, onRetry, onRetryFailed, onRemove, onClear }: {
  items: UploadItem[];
  projectId: string;
  rowsById: ReadonlyMap<string, DocumentRow>;
  busy: boolean;
  onCancel: (id: string) => void;
  onCancelAll: () => void;
  onRetry: (id: string) => void;
  onRetryFailed: () => void;
  onRemove: (id: string) => void;
  onClear: () => void;
}) {
  const [open, setOpen] = useState(true);
  const finished = items.filter((i) => i.state !== "queued" && i.state !== "uploading").length;
  const retryable = items.some((i) => (i.state === "failed" && i.retryable) || i.state === "canceled");
  const failed = items.filter((i) => i.state === "failed").length;
  const share = items.length ? Math.round((finished / items.length) * 100) : 0;

  return (
    <Card title="Upload queue" icon={<ListChecks />} hue="violet" flush
      hint={<span role="status">{finished} of {items.length} finished{failed ? `, ${failed} failed` : ""}</span>}
      actions={(
        <>
          {busy && <Button size="sm" onClick={onCancelAll}>Cancel all</Button>}
          {!busy && retryable && <Button size="sm" icon={<RotateCw />} onClick={onRetryFailed}>Try again</Button>}
          {finished > 0 && <Button size="sm" variant="ghost" onClick={onClear}>Clear finished</Button>}
          <IconButton size="sm" label={open ? "Collapse the upload queue" : "Expand the upload queue"} icon={open ? <ChevronUp /> : <ChevronDown />} onClick={() => setOpen(!open)} />
        </>
      )}>
      <div className="mx-4 mt-1 h-1 overflow-hidden rounded-full bg-[var(--surface-4)]" role="progressbar" aria-label="Upload progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={share}>
        <div className="h-full rounded-full bg-[var(--accent)] transition-[width]" style={{ width: `${share}%` }} />
      </div>
      {open && (
        <ul className="mt-2 max-h-[260px] overflow-auto" aria-label="Files being added">
          {items.map((i) => (
            <QueueRow key={i.id} item={i} projectId={projectId} row={i.document ? rowsById.get(i.document.id) : undefined}
              onCancel={() => onCancel(i.id)} onRetry={() => onRetry(i.id)} onRemove={() => onRemove(i.id)} />
          ))}
        </ul>
      )}
      {!open && <div className="h-2" />}
    </Card>
  );
}
