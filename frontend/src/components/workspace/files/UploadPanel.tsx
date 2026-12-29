// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { CircleAlert, CircleCheck, CircleMinus, Replace, X } from "lucide-react";
import { Button, IconButton, Spinner, cx } from "@/components/shell";
import { formatBytes } from "../ui";
import type { UploadRow } from "./useUploads";

const DONE = new Set(["created", "updated", "unchanged"]);

function Mark({ state }: { state: UploadRow["state"] }) {
  if (state === "sending") return <Spinner size={14} />;
  if (state === "waiting") return <span aria-hidden className="size-2 rounded-full bg-[var(--faint)]" />;
  if (state === "error") return <CircleAlert size={15} className="text-[var(--err)]" aria-hidden />;
  if (state === "unchanged") return <CircleMinus size={15} className="text-[var(--muted)]" aria-hidden />;
  return <CircleCheck size={15} className="text-[var(--ok)]" aria-hidden />;
}

const STATE_TEXT: Record<UploadRow["state"], string> = { waiting: "Waiting", sending: "Uploading", created: "Uploaded", updated: "Replaced", unchanged: "Already there, same content", error: "Not uploaded" };

/** The uploads of one folder: a bar while bytes go out, one line per file with its own result, and Replace for names that hold other content. */
export function UploadPanel({ rows, busy, progress, onReplace, onDismiss }: { rows: UploadRow[]; busy: boolean; progress: number; onReplace: () => void; onDismiss: () => void }) {
  if (rows.length === 0) return null;
  const failed = rows.filter((r) => r.state === "error").length;
  const ok = rows.filter((r) => DONE.has(r.state)).length;
  const retryable = rows.filter((r) => r.retry).length;
  const title = busy ? `Uploading ${rows.length} ${rows.length === 1 ? "file" : "files"}` : failed === 0 ? `${ok} ${ok === 1 ? "file" : "files"} uploaded` : `${ok} uploaded, ${failed} failed`;
  return (
    <section aria-label="Uploads" className="fixed bottom-4 right-4 z-40 flex max-h-[min(420px,70vh)] w-[380px] max-w-[calc(100vw-2rem)] flex-col overflow-hidden rounded-xl border border-[var(--line-strong)] bg-[var(--surface-2)] shadow-[var(--shadow-card)] max-sm:left-4 max-sm:w-auto">
      <div className="flex items-center gap-2 border-b border-[var(--divider)] px-3 py-2">
        <h2 role="status" className="min-w-0 flex-1 truncate text-[13px] font-semibold">{title}</h2>
        <IconButton size="sm" label={busy ? "Uploads cannot be closed while files are sending" : "Close uploads"} icon={<X />} disabled={busy} onClick={onDismiss} />
      </div>
      {busy && (
        <div role="progressbar" aria-label="Upload progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(progress * 100)} className="h-1 bg-[var(--surface-4)]">
          <div className="h-full bg-[var(--accent)] transition-[width]" style={{ width: `${Math.round(progress * 100)}%` }} />
        </div>
      )}
      <ul className="min-h-0 flex-1 overflow-auto py-1">
        {rows.map((r) => (
          <li key={r.key} className="flex items-start gap-2.5 px-3 py-1.5">
            <span className="mt-1 flex size-4 shrink-0 items-center justify-center"><Mark state={r.state} /></span>
            <span className="min-w-0 flex-1">
              <span className="flex items-baseline gap-2">
                <span className="min-w-0 flex-1 truncate" title={r.name}>{r.name}</span>
                {r.size > 0 && <span className="tnum shrink-0 text-[12px] text-[var(--muted)]">{formatBytes(r.size)}</span>}
              </span>
              <span className={cx("block text-[12px] leading-4 break-words", r.state === "error" ? "text-[var(--err)]" : "text-[var(--muted)]")}>{r.state === "error" ? r.message ?? STATE_TEXT.error : STATE_TEXT[r.state]}</span>
            </span>
          </li>
        ))}
      </ul>
      {!busy && retryable > 0 && (
        <div className="flex items-center justify-end gap-2 border-t border-[var(--divider)] px-3 py-2">
          <span className="min-w-0 flex-1 text-[12px] text-[var(--muted)]">{retryable} {retryable === 1 ? "name is" : "names are"} taken by a file with other content.</span>
          <Button size="sm" icon={<Replace />} onClick={onReplace}>Replace {retryable === 1 ? "it" : "them"}</Button>
        </div>
      )}
    </section>
  );
}
