// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { Button, Dialog, toast } from "@/components/shell";
import { KeyValueRows, type KV } from "./KeyValueRows";

/**
 * Start (or repair) a run with different parameter values. `values` are the current values; only the values are editable
 * because a run can only override parameters the job defines.
 */
export function RunWithParametersDialog({ title, description, confirmLabel, values, onConfirm, onClose }: {
  title: string; description: string; confirmLabel: string; values: Record<string, string>;
  /** Receives every parameter with its value. Reject to keep the dialog open. */
  onConfirm: (values: Record<string, string>) => Promise<void>; onClose: () => void;
}) {
  const [rows, setRows] = useState<KV[]>(() => Object.entries(values).map(([key, value]) => ({ key, value })));
  const [busy, setBusy] = useState(false);

  const sent = useRef(false);

  async function go() {
    if (sent.current) return;
    sent.current = true;
    setBusy(true);
    try { await onConfirm(Object.fromEntries(rows.map((r) => [r.key, r.value]))); } catch (e) { toast.error(e); setBusy(false); sent.current = false; }
  }

  return (
    <Dialog title={title} width={640} onClose={onClose}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" onClick={go} loading={busy}>{confirmLabel}</Button></>}>
      <p className="mb-3">{description}</p>
      {rows.length === 0 ? (
        <p className="text-[var(--muted)]">This job has no parameters. Add some under Job parameters to override them for a single run.</p>
      ) : (
        <>
          <div className="mb-1 grid grid-cols-[240px_1fr] gap-2 font-semibold"><span>Key</span><span>Value</span></div>
          <KeyValueRows rows={rows} onChange={setRows} fixedKeys />
        </>
      )}
    </Dialog>
  );
}
