// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type ReactNode } from "react";
import { api } from "@/app/lib";
import { Button, Dialog, Spinner, toast } from "@/components/shell";
import { CodeBlock, StatusDot, useJob, type Job } from "../ui";
import { ErrText } from "./shared";

function JobDialog({ jobId, title, onClose, onDone }: { jobId: string; title: string; onClose: () => void; onDone: () => void }) {
  const { job, error } = useJob(`/api/features/jobs/${jobId}`, () => onDone());
  const running = !job || job.status === "running";
  return (
    <Dialog title={title} width={640} onClose={onClose} footer={<Button variant="primary" onClick={onClose}>{running ? "Run in background" : "Close"}</Button>}>
      <div className="space-y-3 pb-2">
        <div className="flex items-center gap-2">
          {running ? <><Spinner /><span>Materializing...</span></> : <StatusDot status={job.status} label={job.status === "succeeded" ? "Materialization finished" : "Materialization failed"} />}
        </div>
        <ErrText message={error ?? job?.error ?? null} />
        <CodeBlock maxHeight={280}>{job?.log || "Waiting for the job to start..."}</CodeBlock>
      </div>
    </Dialog>
  );
}

/** Starts a materialization job (all views when `views` is empty) and shows its log until it ends. */
export function useMaterialize(onDone: () => void): { start: (views: string[]) => Promise<void>; busy: boolean; dialog: ReactNode } {
  const [busy, setBusy] = useState(false);
  const [running, setRunning] = useState<{ id: string; label: string } | null>(null);

  async function start(views: string[]) {
    setBusy(true);
    try {
      const job = await api<Job>("/api/features/materialize", { method: "POST", body: JSON.stringify({ views }) });
      setRunning({ id: job.id, label: job.label });
    } catch (e) { toast.error(e); }
    finally { setBusy(false); }
  }

  const dialog = running && <JobDialog jobId={running.id} title={running.label} onClose={() => setRunning(null)} onDone={onDone} />;
  return { start, busy, dialog };
}
