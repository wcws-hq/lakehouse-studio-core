// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type ReactNode } from "react";
import { Button, Dialog, Field, Input, toast } from "@/components/shell";

/** Confirmation that stays open while the action runs and keeps open when it fails. */
export function ConfirmDialog({ title, children, action, danger, onClose, onConfirm }:
  { title: string; children: ReactNode; action: string; danger?: boolean; onClose: () => void; onConfirm: () => Promise<void> | void }) {
  const [busy, setBusy] = useState(false);
  const go = async () => {
    setBusy(true);
    try { await onConfirm(); onClose(); } catch (e) { toast.error(e); setBusy(false); }
  };
  return (
    <Dialog title={title} onClose={onClose} width={460} footer={<>
      <Button onClick={onClose} disabled={busy}>Cancel</Button>
      <Button variant={danger ? "danger" : "primary"} loading={busy} onClick={go}>{action}</Button>
    </>}>
      <div className="flex flex-col gap-3">
        <div>{children}</div>
      </div>
    </Dialog>
  );
}

/** Single text field dialog (rename, new branch, new file). */
export function PromptDialog({ title, label, initial = "", placeholder, hint, action, onClose, onSubmit, children }:
  { title: string; label: string; initial?: string; placeholder?: string; hint?: ReactNode; action: string; onClose: () => void; onSubmit: (value: string) => Promise<void>; children?: ReactNode }) {
  const [value, setValue] = useState(initial);
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    if (!value.trim() || busy) return;
    setBusy(true);
    try { await onSubmit(value.trim()); onClose(); } catch (e) { toast.error(e); setBusy(false); }
  };
  return (
    <Dialog title={title} onClose={onClose} width={480} footer={<>
      <Button onClick={onClose} disabled={busy}>Cancel</Button>
      <Button variant="primary" loading={busy} disabled={!value.trim()} onClick={submit}>{action}</Button>
    </>}>
      <form className="flex flex-col gap-3" onSubmit={(e) => { e.preventDefault(); submit(); }}>
        <Field label={label} hint={hint}>
          <Input value={value} onChange={(e) => setValue(e.target.value)} placeholder={placeholder} wrapperClassName="w-full" onFocus={(e) => e.target.select()} />
        </Field>
        {children}
      </form>
    </Dialog>
  );
}
