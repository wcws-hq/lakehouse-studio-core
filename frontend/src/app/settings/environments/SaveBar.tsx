// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Button, cx } from "@/components/shell";

/** Save and Reset buttons for a section that edits a draft. `valid` is false while the draft cannot be saved yet; the bar then says so. */
export function SaveBar({ dirty, valid = true, busy, onSave, onReset, label = "Save changes" }: {
  dirty: boolean; valid?: boolean; busy: boolean; onSave: () => void; onReset: () => void; label?: string;
}) {
  return (
    <div className={cx("ls-glass sticky bottom-4 z-10 mt-6 flex items-center gap-3 rounded-xl border px-4 py-2.5 shadow-[var(--shadow-menu)]", dirty ? "border-[var(--accent-line)]" : "border-[var(--line)]")}>
      <span className={cx("size-2 shrink-0 rounded-full", dirty ? "bg-[var(--warn)] shadow-[0_0_8px_var(--warn)]" : "bg-[var(--faint)]")} aria-hidden />
      <span className={cx("min-w-0 flex-1 truncate", dirty ? (valid ? "text-[var(--text)]" : "text-[var(--warn)]") : "text-[var(--muted)]")}>{!dirty ? "No unsaved changes" : valid ? "You have unsaved changes" : "Fix the highlighted fields to save"}</span>
      <Button disabled={!dirty || busy} onClick={onReset}>Reset</Button>
      <Button variant="primary" disabled={!dirty || !valid} loading={busy} onClick={onSave}>{busy ? "Saving" : label}</Button>
    </div>
  );
}
