// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState, type ReactNode } from "react";
import { Button, Dialog, toast } from "@/components/shell";

/** Confirm an action. If the server refuses it, the reason is shown as an error toast and the dialog stays open. */
export default function ConfirmDialog({ title, children, confirmLabel, danger, onConfirm, onClose }:
  { title: string; children: ReactNode; confirmLabel: string; danger?: boolean; onConfirm: () => Promise<void>; onClose: () => void }) {
  const [busy, setBusy] = useState(false);
  const inflight = useRef(false);

  const confirm = async () => {
    if (inflight.current) return;
    inflight.current = true;
    setBusy(true);
    try {
      await onConfirm();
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
      <Button variant={danger ? "danger" : "primary"} loading={busy} onClick={confirm} data-autofocus>{confirmLabel}</Button>
    </>}>
      <div>{children}</div>
    </Dialog>
  );
}
