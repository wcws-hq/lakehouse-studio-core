// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState, type ReactNode } from "react";
import { Button, Dialog, Field, Input, toast } from "@/components/shell";

/** Confirm a destructive action by typing `expected` (a name or id). The server refuses a wrong value too; this only stops accidents. A refusal shows
 * as an error toast and the dialog stays open; a second click while the request runs does nothing. */
export default function TypedConfirm({ title, expected, confirmLabel, children, onConfirm, onClose }:
  { title: string; expected: string; confirmLabel: string; children: ReactNode; onConfirm: (typed: string) => Promise<void>; onClose: () => void }) {
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const inflight = useRef(false);

  const confirm = async () => {
    if (inflight.current || typed !== expected) return;
    inflight.current = true;
    setBusy(true);
    try {
      await onConfirm(typed);
      onClose();
    } catch (e) {
      toast.error(e);
      inflight.current = false;
      setBusy(false);
    }
  };

  return (
    <Dialog title={title} onClose={onClose} footer={<>
      <Button onClick={onClose} disabled={busy}>Cancel</Button>
      <Button variant="danger" loading={busy} disabled={typed !== expected} onClick={confirm}>{confirmLabel}</Button>
    </>}>
      <div className="flex flex-col gap-3">
        <div>{children}</div>
        <Field label={<>Type <span className="mono">{expected}</span> to confirm</>}>
          <Input value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" spellCheck={false} aria-label="Confirmation" onKeyDown={(e) => { if (e.key === "Enter") void confirm(); }} />
        </Field>
      </div>
    </Dialog>
  );
}
