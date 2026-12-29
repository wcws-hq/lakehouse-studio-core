// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { API } from "@/app/lib";
import { Button } from "@/components/shell/Button";
import { Dialog } from "@/components/shell/Dialog";
import { TextArea } from "@/components/shell/Input";
import { toast } from "@/components/shell/toast";
import { REPORT_ATTACHMENT, REPORT_MAX, randomId, sendReport } from "@/lib/diagnostics";

/**
 * "Report a problem": an optional note, and what is attached spelled out. The client id is made when the dialog opens, so pressing Send again after a
 * failure (or twice) can only ever create one report. Mount it while open: `{open && <ReportDialog onClose={...} />}`.
 */
export function ReportDialog({ onClose }: { onClose: () => void }) {
  const clientId = useRef(randomId(24));
  const [note, setNote] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const send = async () => {
    if (pending) return;
    setPending(true);
    setError(null);
    try {
      const receipt = await sendReport(API, clientId.current, note);
      toast.success(`Report sent. Reference ${receipt.id}`, { key: `report-${clientId.current}` });
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : "The report could not be sent.");
      setPending(false);
    }
  };

  return (
    <Dialog title="Report a problem" width={520} onClose={() => { if (!pending) onClose(); }} dismissOnBackdrop={!pending}
      footer={<>
        <Button onClick={onClose} disabled={pending}>Cancel</Button>
        <Button variant="primary" loading={pending} onClick={() => { void send(); }}>Send report</Button>
      </>}>
      <form className="flex flex-col gap-3" onSubmit={(e) => { e.preventDefault(); void send(); }}>
        <label className="flex flex-col gap-1">
          <span className="font-medium">What happened? <span className="font-normal text-[var(--muted)]">(optional)</span></span>
          <TextArea value={note} rows={5} maxLength={REPORT_MAX} disabled={pending} placeholder="Describe what you were doing and what you expected" onChange={(e) => setNote(e.target.value)} />
          <span className="self-end text-[12px] tabular-nums text-[var(--muted)]" aria-live="polite">{note.length} / {REPORT_MAX}</span>
        </label>
        <p className="text-[12px] leading-5 text-[var(--muted)]">{REPORT_ATTACHMENT}</p>
        {error && <p role="alert" className="text-[var(--err)]">{error}</p>}
      </form>
    </Dialog>
  );
}
