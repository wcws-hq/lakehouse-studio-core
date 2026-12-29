// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState, type ReactNode } from "react";
import { TriangleAlert, ShieldCheck } from "lucide-react";
import { Button, Dialog, Field, IconTile, Input, toast } from "@/components/shell";

/**
 * Asks the user to type `expected` exactly before a risky action. `onConfirm` receives the typed text; the dialog closes when it
 * resolves and stays open (the failure shows as a toast) when it throws.
 */
export function TypedConfirmDialog({ title, body, expected, label, confirmLabel, danger, extra, onConfirm, onClose }: {
  title: ReactNode;
  body: ReactNode;
  expected: string;
  /** Names what is being typed, for example "environment name". */
  label: string;
  confirmLabel: string;
  danger?: boolean;
  extra?: ReactNode;
  onConfirm: (typed: string) => Promise<void> | void;
  onClose: () => void;
}) {
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const sending = useRef(false);
  const ok = typed === expected;

  async function go() {
    if (!ok || sending.current) return;
    sending.current = true;
    setBusy(true);
    try {
      await onConfirm(typed);
      onClose();
    } catch (e) {
      toast.error(e);
      sending.current = false;
      setBusy(false);
    }
  }

  return (
    <Dialog title={title} onClose={onClose} width={480}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant={danger ? "danger" : "primary"} disabled={!ok} loading={busy} onClick={() => void go()}>{confirmLabel}</Button></>}>
      <div className="flex flex-col gap-3 text-[13px] leading-5">
        <div className="flex items-start gap-3">
          <IconTile icon={danger ? <TriangleAlert /> : <ShieldCheck />} hue={danger ? "rose" : "amber"} size="lg" glow />
          <div className="min-w-0 flex-1 pt-0.5">{body}</div>
        </div>
        {extra}
        <Field label={<>Type <span className="mono font-normal">{expected}</span> to confirm</>}>
          <Input aria-label={label} wrapperClassName="w-full" value={typed} onChange={(e) => setTyped(e.target.value)} placeholder={expected} autoComplete="off" spellCheck={false}
            onKeyDown={(e) => { if (e.key === "Enter") void go(); }} />
        </Field>
      </div>
    </Dialog>
  );
}
