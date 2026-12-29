// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type FormEvent } from "react";
import { Button, Dialog, Field, Input } from "@/components/shell";
import { Notice } from "../ui";
import type { DocumentRow } from "../types";

const CONFIRM_WORD = "delete";
const SHOWN = 5;

/** Typed confirmation before documents are removed for good. `onConfirm` resolves when the deletion finished; the dialog then closes. */
export function DeleteDialog({ docs, onClose, onConfirm }: { docs: DocumentRow[]; onClose: () => void; onConfirm: () => Promise<void> }) {
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const ok = typed.trim().toLowerCase() === CONFIRM_WORD;
  const noun = docs.length === 1 ? "document" : "documents";

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!ok || busy) return;
    setBusy(true);
    try { await onConfirm(); } finally { onClose(); }
  }

  return (
    <Dialog title={`Delete ${docs.length} ${noun}`} width={500} onClose={() => { if (!busy) onClose(); }}
      footer={(
        <>
          <Button onClick={onClose} disabled={busy}>Cancel</Button>
          <Button variant="danger" type="submit" form="docintel-delete-form" loading={busy} disabled={!ok}>Delete {docs.length} {noun}</Button>
        </>
      )}>
      <form id="docintel-delete-form" onSubmit={submit} className="flex flex-col gap-3">
        <Notice tone="warn">This removes the stored {docs.length === 1 ? "file" : "files"}, the parsed content, the runs and the rows written to the results table. It cannot be undone.</Notice>
        <ul className="flex flex-col gap-0.5 text-[13px]" aria-label="Documents to delete">
          {docs.slice(0, SHOWN).map((d) => <li key={d.id} className="truncate" title={d.filename}>{d.filename}</li>)}
          {docs.length > SHOWN && <li className="text-[var(--muted)]">and {docs.length - SHOWN} more</li>}
        </ul>
        <Field label={<>Type <span className="font-mono">{CONFIRM_WORD}</span> to confirm</>}>
          <Input value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" spellCheck={false} aria-label={`Type ${CONFIRM_WORD} to confirm`} />
        </Field>
      </form>
    </Dialog>
  );
}
