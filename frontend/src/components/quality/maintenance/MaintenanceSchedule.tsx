// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useState } from "react";
import { READ_ONLY_REASON, useHasPermission } from "@/components/auth/session";
import { Badge, Button } from "@/components/shell";
import { fmtBytes } from "@/components/catalog/api";
import { Section } from "@/components/catalog/delta/parts";
import { describeSchedule } from "@/components/jobs/cron";
import { useFetch, when } from "../shared";
import ConfirmVacuum from "./ConfirmVacuum";
import PolicyDialog from "./PolicyDialog";
import RunsTable from "./RunsTable";
import { LABEL, OPERATIONS, engineQuery, policyUrl, type Operation, type PolicyView, type Run } from "./api";
import { useRunNow } from "./useRunNow";

function scheduleText(view: PolicyView, op: Operation): string {
  const cfg = view.policy?.[op];
  if (!cfg?.enabled) return "Not scheduled";
  return `${describeSchedule({ cron: cfg.cron, timezone: cfg.timezone, paused: false })}. Next run ${when(view.policy?.next[op])}`;
}

/** The maintenance schedule of one Delta table: what is scheduled, the VACUUM safety status, run-now buttons and the latest runs. */
export default function MaintenanceSchedule({ fqn, engine = null, onChanged }: { fqn: string; engine?: string | null; onChanged?: () => void }) {
  const view = useFetch<PolicyView>(policyUrl(fqn) + engineQuery(engine), 15000);
  const runs = useFetch<Run[]>(`/api/maintenance/runs?limit=5&table=${encodeURIComponent(fqn)}`, 15000);
  const [editing, setEditing] = useState(false);
  const canWrite = useHasPermission("catalog.write"); // schedules and run-now buttons need it; the server answers 403 otherwise
  const [confirming, setConfirming] = useState(false);
  const refresh = () => { view.reload(); runs.reload(); onChanged?.(); };
  const { busy, run } = useRunNow(refresh);
  const v = view.data;
  const working = busy !== null || v?.running === true || !canWrite;
  const state = v?.table;

  return (
    <Section title="Maintenance schedule" description="Run OPTIMIZE, VACUUM and checkpoints on a schedule instead of by hand. Scheduled runs act as the policy owner and are listed below.">
      {view.error && !v ? <div role="alert" className="text-[var(--err)]">{view.error}</div> : !v ? null : (
        <>
          {state?.recommend_optimize && (
            <div className="flex items-center gap-2">
              <Badge tone="warn">Many small files</Badge>
              <span className="text-[var(--muted)]">{state.num_files} files averaging {fmtBytes(state.avg_file_size)}: OPTIMIZE would compact them.</span>
            </div>
          )}
          <dl className="grid grid-cols-[110px_1fr] gap-x-4 gap-y-1">
            {OPERATIONS.map((op) => (
              <div key={op} className="contents">
                <dt className="font-semibold">{LABEL[op]}</dt>
                <dd className={v.policy?.[op].enabled ? "" : "text-[var(--muted)]"}>{scheduleText(v, op)}</dd>
              </div>
            ))}
            <dt className="font-semibold">Dry run first</dt>
            <dd className="text-[var(--muted)]">
              {!v.vacuum.required ? "Off for this table: a scheduled VACUUM deletes without a dry run."
                : v.vacuum.unlocked ? `VACUUM may delete: a dry run finished ${when(v.vacuum.dry_run_at)} and counts until ${when(v.vacuum.expires_at)}.`
                : "VACUUM is locked: the next scheduled run is a dry run that deletes nothing, and a successful one unlocks deletes."}
            </dd>
          </dl>
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="primary" disabled={!canWrite} title={canWrite ? undefined : READ_ONLY_REASON} onClick={() => setEditing(true)}>{v.policy ? "Edit schedule" : "Set up schedule"}</Button>
            <Button loading={busy === `${fqn}:optimize:false`} disabled={working} title={canWrite ? undefined : READ_ONLY_REASON} onClick={() => run(fqn, engine, "optimize")}>Optimize now</Button>
            <Button loading={busy === `${fqn}:vacuum:true`} disabled={working} title={canWrite ? undefined : READ_ONLY_REASON} onClick={() => run(fqn, engine, "vacuum", true)}>Dry run VACUUM</Button>
            <Button variant="danger" loading={busy === `${fqn}:vacuum:false`} disabled={working || !v.vacuum.unlocked} onClick={() => setConfirming(true)}
              title={!canWrite ? READ_ONLY_REASON : v.vacuum.unlocked ? undefined : "Run a dry run first"}>Run VACUUM</Button>
            <Button loading={busy === `${fqn}:checkpoint:false`} disabled={working} title={canWrite ? undefined : READ_ONLY_REASON} onClick={() => run(fqn, engine, "checkpoint")}>Checkpoint now</Button>
          </div>
        </>
      )}
      <div>
        <div className="mb-1 flex items-center justify-between">
          <span className="font-semibold">Latest runs</span>
          <Link href={`/quality/maintenance?table=${encodeURIComponent(fqn)}`} className="text-[var(--link)] hover:underline">All maintenance runs</Link>
        </div>
        <RunsTable runs={runs.data ?? []} loading={!runs.data && !runs.error} error={runs.error} onRetry={runs.reload} empty="No maintenance runs for this table yet" />
      </div>
      {editing && <PolicyDialog fqn={fqn} engine={engine} onClose={() => setEditing(false)} onSaved={refresh} />}
      {confirming && v && <ConfirmVacuum fqn={fqn} retentionHours={v.policy?.vacuum.retention_hours ?? v.defaults.vacuum.retention_hours} onClose={() => setConfirming(false)} onConfirm={() => run(fqn, engine, "vacuum")} />}
    </Section>
  );
}
