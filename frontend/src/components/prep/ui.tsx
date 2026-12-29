// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Button, Dialog, Field, Input, toast } from "@/components/shell";

/** Dialog that asks for one line of text, used for naming and renaming. A failing action keeps it open and reports the error as a toast. */
export function NameDialog({ title, label, initial, confirmLabel, onConfirm, onClose }: {
  title: string; label: string; initial: string; confirmLabel: string; onConfirm: (name: string) => Promise<void>; onClose: () => void;
}) {
  const [value, setValue] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function go() {
    if (!value.trim()) { setError("Enter a name"); return; }
    setBusy(true); setError(null);
    try { await onConfirm(value.trim()); } catch (e) { toast.error(e); setBusy(false); }
  }
  return (
    <Dialog title={title} onClose={() => { if (!busy) onClose(); }} width={440}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" onClick={go} loading={busy}>{confirmLabel}</Button></>}>
      <Field label={label} error={error}>
        <Input autoFocus value={value} onChange={(e) => setValue(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") void go(); }} maxLength={80} wrapperClassName="w-full" />
      </Field>
    </Dialog>
  );
}
