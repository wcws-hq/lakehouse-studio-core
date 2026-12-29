// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { CircleAlert, Copy, FlaskConical, Save } from "lucide-react";
import { Button, Input, Skeleton } from "@/components/shell";
import { MAX_NOTE_CHARS, type FieldError } from "../types";

export type SummaryCardProps = {
  summary: string[]; checking: boolean; errors: FieldError[] | null; editable: boolean; dirty: boolean; saving: boolean; version: number;
  note: string; onNote: (v: string) => void; onSave: () => void; onTest: (() => void) | null; onClone: (() => void) | null;
};

/** What the draft does in plain sentences (from the server, so they match the version history), validation problems by field, and the save controls. */
export default function SummaryCard({ summary, checking, errors, editable, dirty, saving, version, note, onNote, onSave, onTest, onClone }: SummaryCardProps) {
  const invalid = !!errors && errors.length > 0;
  return (
    <section aria-labelledby="summary-title" className="rounded-xl border border-[var(--line)] bg-[var(--surface-1)]">
      <header className="flex items-center justify-between gap-2 border-b border-[var(--divider)] px-4 py-3">
        <h2 id="summary-title" className="text-[14px] font-semibold">What this policy does</h2>
        {editable && <span className="text-[12px] text-[var(--muted)]" role="status">{checking ? "Checking..." : dirty ? "Unsaved changes" : "Saved"}</span>}
      </header>
      <div className="space-y-4 px-4 py-3">
        {editable && (
          <div className="space-y-2">
            <label className="flex flex-col gap-1">
              <span className="font-medium">Note for this version</span>
              <Input value={note} maxLength={MAX_NOTE_CHARS} onChange={(e) => onNote(e.target.value)} placeholder="Optional, for example: block card numbers" wrapperClassName="w-full" />
            </label>
            <Button variant="primary" className="w-full" icon={<Save />} loading={saving} disabled={!dirty || invalid} onClick={onSave}>
              {dirty ? `Save as version ${version + 1}` : "No changes to save"}
            </Button>
            <p className="text-[12px] text-[var(--muted)]">Saving adds an immutable version. Scopes that follow the latest version use it at once; pinned scopes keep theirs.</p>
          </div>
        )}
        {(onClone || onTest) && (
          <div className="flex flex-wrap gap-2">
            {onClone && <Button icon={<Copy />} onClick={onClone}>Clone</Button>}
            {onTest && <Button icon={<FlaskConical />} onClick={onTest}>{editable ? "Test a prompt with this draft" : "Test a prompt"}</Button>}
          </div>
        )}
        {invalid && (
          <div role="alert" className="rounded-lg border border-[var(--accent-6-line)] bg-[var(--err-bg)] px-3 py-2 text-[13px] text-[var(--err)]">
            <div className="mb-1 flex items-center gap-1.5 font-medium"><CircleAlert size={14} aria-hidden /> Fix {errors.length === 1 ? "this problem" : `these ${errors.length} problems`} to save</div>
            <ul className="space-y-0.5">{errors.map((e) => <li key={`${e.path}-${e.msg}`}><span className="mono">{e.path || "policy"}</span>: {e.msg}</li>)}</ul>
          </div>
        )}
        <div className="border-t border-[var(--divider)] pt-3">
          {summary.length === 0 ? <Skeleton className="h-24 w-full" /> : (
            <ul aria-label="Policy summary" className="space-y-1.5">
              {summary.map((s) => (
                <li key={s} className="flex gap-2 text-[13px] leading-5"><span aria-hidden className="mt-2 size-1 shrink-0 rounded-full bg-[var(--accent)]" /><span>{s}</span></li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </section>
  );
}
