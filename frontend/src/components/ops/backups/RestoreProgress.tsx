// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { CircleAlert, CircleCheck, Circle } from "lucide-react";
import { useEffect } from "react";
import { useFetch } from "@/components/admin/ui";
import { Spinner } from "@/components/shell";
import type { RestoreJob } from "./types";

/** Polls a restore job of the control plane and lists its steps. `onFinished` runs once when the job is done or has failed. */
export default function RestoreProgress({ jobId, initial, onFinished }: { jobId: string; initial: RestoreJob; onFinished: (job: RestoreJob) => void }) {
  const job = useFetch<RestoreJob>(`/api/environments/restore-jobs/${jobId}`, 1500);
  const current = job.data?.id === jobId ? job.data : initial;
  const finished = current.state !== "running";

  useEffect(() => {
    if (finished) onFinished(current);
  }, [finished]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <div className="grid gap-3" role="status" aria-live="polite">
      <ol className="grid gap-2">
        {current.steps.map((s) => (
          <li key={s.key} className="flex items-center gap-2">
            {s.state === "done" && <CircleCheck size={16} className="shrink-0 text-[var(--ok)]" />}
            {s.state === "running" && <Spinner size={16} />}
            {s.state === "failed" && <CircleAlert size={16} className="shrink-0 text-[var(--err)]" />}
            {s.state === "pending" && <Circle size={16} className="shrink-0 text-[var(--faint)]" />}
            <span className={s.state === "pending" ? "text-[var(--muted)]" : undefined}>{s.label}</span>
            {s.state === "running" && current.detail && <span className="truncate text-[12px] text-[var(--muted)]">{current.detail}</span>}
          </li>
        ))}
      </ol>
      {current.state === "ok" && (
        <p className="rounded border border-[var(--ok)] bg-[var(--ok-bg)] px-3 py-2">
          {current.mode === "in-place" ? "The environment was restored and is running again." : "The new environment was created from the backup."}
          {current.pre_restore_backup_id && " A safety backup of the previous state is in the list."}
        </p>
      )}
      {current.state === "failed" && <p role="alert" className="rounded border border-[var(--err)] bg-[var(--err-bg)] px-3 py-2 text-[var(--err)]">{current.error}</p>}
      {job.error && current.state === "running" && <p className="text-[12px] text-[var(--muted)]">Waiting for the server: {job.error}</p>}
    </div>
  );
}
