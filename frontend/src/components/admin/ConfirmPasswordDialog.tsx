// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type ReactNode } from "react";
import { Button } from "@/components/shell/Button";
import { Dialog } from "@/components/shell/Dialog";
import { Field, Input } from "@/components/shell/Input";
import { toast } from "@/components/shell/toast";

/**
 * A small dialog that asks for the current password and runs `onSubmit` with it.
 * Failures show as a toast and the buttons are disabled while the request runs. `onSubmit` closes the dialog on success
 * (by calling `onClose` or opening something else); a rejection keeps it open with the message.
 * Without `askPassword` it is a plain confirmation.
 */
export function ConfirmPasswordDialog({ title, description, confirmLabel, danger, askPassword = true, canSubmit = true, children, onSubmit, onClose }: {
  title: string; description?: ReactNode; confirmLabel: string; danger?: boolean; askPassword?: boolean; canSubmit?: boolean;
  children?: ReactNode; onSubmit: (password: string) => Promise<void>; onClose: () => void;
}) {
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const valid = canSubmit && (!askPassword || password !== "");

  async function submit() {
    if (busy || !valid) return;
    setBusy(true);
    try {
      await onSubmit(password);
    } catch (e) {
      toast.error(e);
      setBusy(false);
    }
  }

  return (
    <Dialog title={title} onClose={() => { if (!busy) onClose(); }} dismissOnBackdrop={false} footer={<>
      <Button disabled={busy} onClick={onClose}>Cancel</Button>
      <Button variant={danger ? "danger" : "primary"} loading={busy} disabled={!valid} onClick={submit}>{confirmLabel}</Button>
    </>}>
      <form className="flex flex-col gap-3" onSubmit={(e) => { e.preventDefault(); submit(); }}>
        {description && <p className="text-[var(--muted)]">{description}</p>}
        {children}
        {askPassword && (
          <Field label="Your password">
            <Input type="password" autoFocus autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} wrapperClassName="w-full" />
          </Field>
        )}
        <button type="submit" hidden />
      </form>
    </Dialog>
  );
}
