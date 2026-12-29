// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Eraser } from "lucide-react";
import { useState } from "react";
import { ConfirmDialog, fmtBytes } from "@/components/admin/ui";
import { Button, toast } from "@/components/shell";
import { Fact } from "@/components/ops/dashboard/ui";
import { MANAGE_HINT, dx } from "../api";
import type { PurgeResult, Settings } from "../types";
import { GatedButton, Section, When } from "../ui";
import { NumberField, type SectionProps } from "./fields";

type Props = SectionProps & { dirty: boolean; onPurged: () => void };

/** Days to keep each class of data and the size cap. Purge applies the saved values, so it waits for unsaved edits. */
export function RetentionSection({ d, set, errors, ro, dirty, onPurged }: Props) {
  const r = d.retention;
  const [confirm, setConfirm] = useState(false);
  const [result, setResult] = useState<PurgeResult | null>(null);
  return (
    <Section title="Retention" note="Older rows are deleted automatically. When the database passes the cap, the oldest rows go first.">
      <NumberField path="retention.activity_days" label="Request log" value={r.activity_days} onChange={(v) => set((x) => { x.retention.activity_days = v; })} disabled={ro} error={errors["retention.activity_days"]} />
      <NumberField path="retention.errors_days" label="Errors and issues" value={r.errors_days} onChange={(v) => set((x) => { x.retention.errors_days = v; })} disabled={ro} error={errors["retention.errors_days"]} />
      <NumberField path="retention.ux_trail_days" label="UX trail" value={r.ux_trail_days} onChange={(v) => set((x) => { x.retention.ux_trail_days = v; })} disabled={ro} error={errors["retention.ux_trail_days"]} />
      <NumberField path="retention.reports_days" label="Reports" value={r.reports_days} onChange={(v) => set((x) => { x.retention.reports_days = v; })} disabled={ro} error={errors["retention.reports_days"]} />
      <NumberField path="retention.max_storage_mb" label="Storage cap" hint="The diagnostics database never grows past this." value={r.max_storage_mb} onChange={(v) => set((x) => { x.retention.max_storage_mb = v; })} disabled={ro} error={errors["retention.max_storage_mb"]} />
      <div className="mt-4 flex flex-wrap items-center gap-3 border-t border-[var(--divider)] pt-4">
        <GatedButton allowed={!ro} hint={MANAGE_HINT}>
          <Button icon={<Eraser />} disabled={ro || dirty} onClick={() => setConfirm(true)}>Run purge now</Button>
        </GatedButton>
        {dirty && <span className="text-[12px] text-[var(--muted)]">Save your changes first: the purge uses the saved values.</span>}
      </div>
      {result && (
        <div role="status" className="mt-3 rounded-md border border-[var(--line)] bg-[var(--surface-2)] px-3 py-2 text-[13px]">
          <div className="mb-1 font-medium">Purge finished</div>
          <Fact label="Request log rows deleted">{result.deleted.activity.toLocaleString()}</Fact>
          <Fact label="Error rows deleted">{result.deleted.errors.toLocaleString()}</Fact>
          <Fact label="UX trail rows deleted">{result.deleted.ux_trail.toLocaleString()}</Fact>
          <Fact label="Report rows deleted">{result.deleted.reports.toLocaleString()}</Fact>
          <Fact label="Rows evicted to meet the cap">{result.evicted.toLocaleString()}</Fact>
          <Fact label="Database size now">{fmtBytes(result.db_bytes)}</Fact>
        </div>
      )}
      {confirm && (
        <ConfirmDialog title="Run the purge now" confirmLabel="Delete expired data" danger onClose={() => setConfirm(false)}
          body={<p>This permanently deletes everything older than the retention periods above, and the oldest rows beyond the storage cap. The purge is recorded in the audit log.</p>}
          onConfirm={async () => {
            const res = await dx.purge();
            setResult(res);
            toast.success("Purge finished");
            onPurged();
          }} />
      )}
    </Section>
  );
}

/** Read-only figures about the diagnostics database. */
export function DataSection({ stats }: { stats: Settings["stats"] }) {
  const used = stats.cap_bytes > 0 ? Math.min(1, stats.db_bytes / stats.cap_bytes) : 0;
  return (
    <Section title="Data" note="What diagnostics holds right now.">
      <Fact label="Database size">{fmtBytes(stats.db_bytes)} of {fmtBytes(stats.cap_bytes)} ({Math.round(used * 100)}%)</Fact>
      <Fact label="Issues">{stats.rows.issues.toLocaleString()}</Fact>
      <Fact label="Occurrences">{stats.rows.occurrences.toLocaleString()}</Fact>
      <Fact label="Request log rows">{stats.rows.activity.toLocaleString()}</Fact>
      <Fact label="UX trail rows">{stats.rows.ux_trail.toLocaleString()}</Fact>
      <Fact label="Reports">{stats.rows.reports.toLocaleString()}</Fact>
      <Fact label="Writer queue depth">{stats.queue_depth.toLocaleString()}</Fact>
      <Fact label="Dropped since start">{stats.dropped_total.toLocaleString()}</Fact>
      <Fact label="Last purge"><When iso={stats.last_purge} /></Fact>
    </Section>
  );
}
