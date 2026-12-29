// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Layers, Play, RefreshCw, Square } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/app/lib";
import { ErrorBanner } from "@/components/admin/ui";
import TypedConfirm from "@/components/lakebase/TypedConfirm";
import { Card } from "@/components/ops/dashboard/ui";
import { Badge, Button, toast, type BadgeTone } from "@/components/shell";
import { JOB_ACTIVE, JOB_POLL_MS, type Job } from "./types";
import { Notice, Progress, fmtDateTime, fmtInt, messageOf } from "./ui";

const JOB_URL = "/api/ai-protection/migration";
const JOB_TONE: Record<string, BadgeTone> = { queued: "info", running: "info", done: "ok", failed: "err", cancelled: "warn", none: "neutral" };
const JOB_LABEL: Record<string, string> = { queued: "Queued", running: "Running", done: "Finished", failed: "Failed", cancelled: "Cancelled", none: "Never run" };
const KIND_LABEL = { migrate: "Seal existing content", reseal: "Re-seal to the current key" } as const;

export const isActive = (job: Job | null) => !!job && JOB_ACTIVE.includes(job.state);

/** The running migration or re-seal job, else the last one. While it runs it is read every JOB_POLL_MS; `adopt` takes a job a request just returned. */
export function useJob(onSettled: () => void) {
  const [job, setJob] = useState<Job | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const settled = useRef(onSettled);
  useEffect(() => { settled.current = onSettled; });

  useEffect(() => {
    let alive = true;
    let timer: number | undefined;
    let wasActive = false;
    const load = async () => {
      try {
        const j = await api<Job>(JOB_URL);
        if (!alive) return;
        setJob(j);
        setError(null);
        if (isActive(j)) { wasActive = true; timer = window.setTimeout(() => void load(), JOB_POLL_MS); } else if (wasActive) settled.current();
      } catch (e) {
        if (alive) setError(messageOf(e));
      }
    };
    void load();
    return () => { alive = false; window.clearTimeout(timer); };
  }, [tick]);

  const adopt = useCallback((j: Job) => { setJob(j); setTick((t) => t + 1); }, []);
  return { job, error, adopt };
}

/** Progress of a job per store. Resuming is automatic: a job that was running when the server stopped continues from its last finished batch. */
export function JobProgress({ job }: { job: Job }) {
  const targets = Object.entries(job.targets);
  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2 text-[13px]">
        <Badge tone={JOB_TONE[job.state] ?? "neutral"} dot>{JOB_LABEL[job.state] ?? job.state}</Badge>
        {job.kind && <span>{KIND_LABEL[job.kind]}{job.dry_run ? " (dry run, nothing changed)" : ""}</span>}
        {isActive(job) && <span className="tnum text-[var(--muted)]">{job.percent}%, {fmtInt(job.done)} of {fmtInt(job.total)} rows{job.rows_per_second > 0 ? `, ${job.rows_per_second} rows/s` : ""}{job.eta_seconds !== null ? `, about ${job.eta_seconds} s left` : ""}</span>}
      </div>
      {job.state !== "none" && <Progress percent={job.percent} label="Job progress" tone={job.state === "done" ? "ok" : undefined} />}
      {targets.length > 0 && (
        <ul className="grid gap-x-8 gap-y-3 md:grid-cols-2" aria-label="Progress per store">
          {targets.map(([name, t]) => (
            <li key={name}>
              <div className="flex justify-between gap-3 text-[13px]"><span className="truncate font-medium">{name}</span>
                <span className="tnum text-[var(--muted)]">{job.dry_run ? `${fmtInt(t.plaintext)} to seal, ${fmtInt(t.sealed)} sealed` : `${fmtInt(t.done)} of ${fmtInt(t.total)}`}</span></div>
              <div className="mt-1.5"><Progress percent={t.percent} label={`${name} progress`} tone={t.state === "done" ? "ok" : undefined} /></div>
            </li>
          ))}
        </ul>
      )}
      {job.error && <ErrorBanner>{job.error}</ErrorBanner>}
    </div>
  );
}

/** Seal existing plaintext: a dry run that only counts, a real run behind a typed confirmation, live progress and cancel. */
export default function MigrationPanel({ job, error, adopt, canManage }: { job: Job | null; error: string | null; adopt: (j: Job) => void; canManage: boolean }) {
  const [starting, setStarting] = useState<"dry" | "cancel" | null>(null);
  const [confirm, setConfirm] = useState<"migrate" | "reseal" | null>(null);
  const inflight = useRef(false);
  const active = isActive(job);

  async function post(path: string, body: object, label: "dry" | "cancel" | null) {
    if (inflight.current) return;
    inflight.current = true;
    setStarting(label);
    try {
      adopt(await api<Job>(path, { method: "POST", body: JSON.stringify(body) }));
    } catch {
      // the api helper already toasted the reason
    } finally {
      inflight.current = false;
      setStarting(null);
    }
  }
  const startReal = async (kind: "migrate" | "reseal") => {
    adopt(await api<Job>(JOB_URL, { method: "POST", body: JSON.stringify({ kind, dry_run: false, confirm: kind }) }));
    toast.success(kind === "migrate" ? "Migration started" : "Re-seal started");
  };

  return (
    <Card title="Migration" icon={<Layers />} hue="blue" loading={!job && !error}
      note="Seals content that was stored before encryption was on, and re-seals older key versions.">
      <div className="flex flex-col gap-4">
        {error && <ErrorBanner>{error}</ErrorBanner>}
        {job && <JobProgress job={job} />}
        {job && job.state !== "none" && !active && (
          <p className="text-[12px] text-[var(--muted)]">Last job by {job.actor ?? "n/a"}, started {fmtDateTime(job.started_at ?? job.created_at)}, ended {fmtDateTime(job.finished_at)}.</p>
        )}
        <Notice title="Safe to interrupt">
          The job works in small batches and each batch is one transaction. If you cancel, or the server restarts, nothing is half sealed, and the job continues from where it stopped. Running it again only handles what is left.
        </Notice>
        {canManage && (
          <div className="flex flex-wrap items-center gap-2">
            <Button icon={<RefreshCw />} loading={starting === "dry"} disabled={active || starting !== null} onClick={() => void post(JOB_URL, { kind: "migrate", dry_run: true }, "dry")}>Dry run</Button>
            <Button variant="primary" icon={<Play />} disabled={active || starting !== null} onClick={() => setConfirm("migrate")}>Start migration</Button>
            <Button disabled={active || starting !== null} onClick={() => setConfirm("reseal")}>Re-seal older key versions</Button>
            {active && <Button variant="danger" icon={<Square />} loading={starting === "cancel"} disabled={starting !== null} onClick={() => void post(`${JOB_URL}/cancel`, {}, "cancel")}>Cancel job</Button>}
          </div>
        )}
      </div>
      {confirm && (
        <TypedConfirm title={confirm === "migrate" ? "Start migration" : "Re-seal older key versions"} expected={confirm} confirmLabel="Start" onClose={() => setConfirm(null)} onConfirm={() => startReal(confirm)}>
          {confirm === "migrate"
            ? "Every stored AI chat, run and trace that is still readable as plain text is sealed with the current data key. Content stays readable to the people who may read it. Run a dry run first to see how many rows this touches."
            : "Content sealed with an older data key is sealed again with the current one, so an old key version can be retired. Nothing is lost and content stays readable to the people who may read it."}
        </TypedConfirm>
      )}
    </Card>
  );
}
