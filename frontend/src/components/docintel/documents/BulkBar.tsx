// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Play, RefreshCw, Trash2, X } from "lucide-react";
import { Button, IconButton } from "@/components/shell";
import { ExportMenu } from "@/components/export";
import type { ExportFrame } from "@/components/export/client";

/** Actions on the selected rows. Appears while at least one row is selected. */
export function BulkBar({ count, fileName, canRun, canManage, busy, frame, onProcess, onRerun, onDelete, onClear }: {
  count: number;
  fileName: string;
  canRun: boolean;
  canManage: boolean;
  busy: boolean;
  frame: () => ExportFrame | null;
  onProcess: () => void;
  onRerun: () => void;
  onDelete: () => void;
  onClear: () => void;
}) {
  // The bar's slot is always there, so choosing a row never moves the table under the pointer.
  if (count === 0) {
    return <div className="flex h-12 items-center px-3 text-[13px] text-[var(--muted)]">Select documents to process, re-run, download or delete them.</div>;
  }
  return (
    <div role="toolbar" aria-label="Actions for the selected documents"
      className="flex h-12 items-center gap-2 overflow-x-auto rounded-xl border border-[var(--accent-line)] bg-[var(--accent-bg)] px-3">
      <span className="mr-1 shrink-0 whitespace-nowrap font-medium" role="status">{count} selected</span>
      <Button size="sm" variant="primary" icon={<Play />} loading={busy} disabled={!canRun} title={canRun ? undefined : "Your role cannot run documents"} onClick={onProcess}>Process</Button>
      <Button size="sm" icon={<RefreshCw />} disabled={!canRun || busy} title={canRun ? undefined : "Your role cannot run documents"} onClick={onRerun}>Re-run with other versions</Button>
      <ExportMenu variant="button" subject="selected rows" fileName={`${fileName}-selected`} frame={frame} />
      <Button size="sm" variant="danger" icon={<Trash2 />} disabled={!canManage || busy} title={canManage ? undefined : "Your role cannot delete documents"} onClick={onDelete}>Delete</Button>
      <span className="flex-1" />
      <IconButton size="sm" label="Clear selection" icon={<X />} onClick={onClear} />
    </div>
  );
}
