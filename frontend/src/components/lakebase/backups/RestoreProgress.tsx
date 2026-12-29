// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef } from "react";
import { CircleCheck, CircleDashed, CircleX } from "lucide-react";
import { useFetch } from "@/components/admin/ui";
import { Button, Dialog, Spinner } from "@/components/shell";
import Notice from "@/components/compute/Notice";
import { useInstance } from "../context";
import type { RestoreJob, RestoreStep } from "./types";

const POLL_MS = 2000;

function StepIcon({ status }: { status: RestoreStep["status"] }) {
  if (status === "running") return <Spinner size={16} className="text-[var(--accent-text)]" />;
  if (status === "done") return <CircleCheck size={16} className="text-[var(--ok)]" aria-label="Done" />;
  if (status === "failed") return <CircleX size={16} className="text-[var(--err)]" aria-label="Failed" />;
  return <CircleDashed size={16} className="text-[var(--faint)]" aria-label="Waiting" />;
}

/** Steps of one restore job, polled until it ends. On success of a restore to a new instance the person can switch to it. */
export default function RestoreProgress({ job: first, onFinished, onClose }: { job: RestoreJob; onFinished: () => void; onClose: () => void }) {
  const lb = useInstance();
  const fetched = useFetch<RestoreJob>(`/api/lakebase/${lb.ref}/backups/restores/${first.id}`, first.status === "running" ? POLL_MS : 0);
  const job = fetched.data ?? first;
  const running = job.status === "running";
  const reported = useRef(false);
  useEffect(() => {
    if (!running && !reported.current) {
      reported.current = true;
      onFinished();
    }
  }, [running, onFinished]);

  const title = job.mode === "new_instance" ? `Restoring to ${job.clone_id ?? "a new instance"}` : "Replacing this instance";
  return (
    <Dialog title={title} description={job.target ? `Target: ${job.target}` : undefined} onClose={running ? () => undefined : onClose} dismissOnBackdrop={!running}
      footer={running
        ? <Button onClick={onClose}>Hide (it keeps running)</Button>
        : <>
          {job.status === "succeeded" && job.clone_id && <Button variant="primary" onClick={() => { lb.select(job.clone_id as string); onClose(); }}>Open {job.clone_id}</Button>}
          <Button onClick={onClose}>Close</Button>
        </>}>
      <div className="flex flex-col gap-3">
        <ol className="flex flex-col gap-2.5">
          {job.steps.map((s) => (
            <li key={s.key} className="flex items-center gap-2.5">
              <StepIcon status={s.status} />
              <span className={s.status === "pending" ? "text-[var(--muted)]" : undefined}>{s.label}</span>
              {s.detail && <span className="mono text-[12px] text-[var(--muted)]">{s.detail}</span>}
            </li>
          ))}
        </ol>
        {fetched.error && <Notice tone="warn">Could not read the progress: {fetched.error}. The restore keeps running on the server.</Notice>}
        {job.status === "failed" && <Notice>{job.error ?? "The restore failed."}{job.mode === "new_instance" ? " The unfinished copy was removed." : ""}</Notice>}
        {job.status === "succeeded" && <Notice tone="ok">{job.mode === "new_instance" ? `${job.clone_id} is running with its own admin password. This instance was not changed.` : "The data is restored and the instance is running again."}</Notice>}
      </div>
    </Dialog>
  );
}
