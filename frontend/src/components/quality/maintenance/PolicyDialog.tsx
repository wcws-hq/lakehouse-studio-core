// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type ReactNode } from "react";
import { Bell, Eraser, Layers, Stamp } from "lucide-react";
import { Badge, Button, Dialog, Field, IconTile, Input, Spinner, toast, type Hue } from "@/components/shell";
import { Check, Toggle } from "@/components/admin/ui";
import { fmtBytes } from "@/components/catalog/api";
import { Notice, send, useFetch, when } from "../shared";
import CronField from "./CronField";
import { engineQuery, policyUrl, type Operation, type PolicyView, type Schedule, type Settings } from "./api";

const DEFAULT_CRON: Record<Operation, string> = { optimize: "0 2 * * *", vacuum: "0 3 * * *", checkpoint: "0 4 * * *" };

function Block({ title, description, enabled, onToggle, icon, hue, children }: { title: string; description: ReactNode; enabled: boolean; onToggle: (on: boolean) => void; icon: ReactNode; hue: Hue; children: ReactNode }) {
  return (
    <section className="rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4">
      <div className="flex items-start gap-3">
        <IconTile icon={icon} hue={hue} size="sm" />
        <div className="min-w-0 flex-1">
          <div className="font-semibold leading-6">{title}</div>
          <p className="text-[var(--muted)]">{description}</p>
        </div>
        <Toggle checked={enabled} onChange={onToggle} label={`Schedule ${title}`} />
      </div>
      {enabled && <div className="mt-3 flex flex-col gap-3 border-t border-[var(--divider)] pt-3">{children}</div>}
    </section>
  );
}

function vacuumNote(view: PolicyView, draft: Settings): ReactNode {
  const v = draft.vacuum;
  if (!v.dry_run_first) {
    return <span className="text-[var(--warn)]">Dry run first is off: a scheduled VACUUM deletes files as soon as it runs. Files newer than the retention window are still never deleted.</span>;
  }
  if (!view.policy) return "Save the policy, then run a dry run on the table. A dry run made before the policy exists does not count.";
  if (view.vacuum.unlocked) {
    return <span className="text-[var(--ok)]">Deletes unlocked: a dry run finished {when(view.vacuum.dry_run_at)} and counts until {when(view.vacuum.expires_at)}.</span>;
  }
  return "Locked: the next scheduled VACUUM is a dry run and deletes nothing. A successful dry run (scheduled or Dry run now) unlocks the one after it.";
}

function Editor({ view, engine, onClose, onSaved }: { view: PolicyView; engine: string | null; onClose: () => void; onSaved: () => void }) {
  const [draft, setDraft] = useState<Settings>(() => structuredClone(view.policy ?? view.defaults));
  const [zText, setZText] = useState(draft.optimize.z_order.join(", "));
  const [busy, setBusy] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const { limits, table } = view;
  const retention = draft.vacuum.retention_hours;
  const retentionLow = !Number.isFinite(retention) || retention < limits.min_retention_hours;
  const days = draft.vacuum.dry_run_days;
  const daysBad = !Number.isInteger(days) || days < 1 || days > limits.max_dry_run_days;
  const cronMissing = (s: Schedule) => s.enabled && !s.cron.trim();
  const invalid = retentionLow || (draft.vacuum.dry_run_first && daysBad) || cronMissing(draft.optimize) || cronMissing(draft.vacuum) || cronMissing(draft.checkpoint);

  const patch = (next: Partial<Settings>) => setDraft((d) => ({ ...d, ...next }));
  /** Turning a schedule on starts from a daily schedule instead of an empty cron field. */
  const toggle = (op: Operation) => (enabled: boolean) => setDraft((d) => ({ ...d, [op]: { ...d[op], enabled, cron: enabled && !d[op].cron.trim() ? DEFAULT_CRON[op] : d[op].cron } }));

  async function save() {
    setBusy(true);
    try {
      const z_order = zText.split(",").map((c) => c.trim()).filter(Boolean);
      await send<PolicyView>("PUT", policyUrl(view.fqn), { ...draft, optimize: { ...draft.optimize, z_order }, engine });
      toast.success("Maintenance schedule saved");
      onSaved();
      onClose();
    } catch (e) {
      toast.error(e);
      setBusy(false);
    }
  }

  async function remove() {
    setBusy(true);
    try {
      await send<void>("DELETE", policyUrl(view.fqn));
      toast.success("Maintenance schedule deleted");
      onSaved();
      onClose();
    } catch (e) {
      toast.error(e);
      setBusy(false);
    }
  }

  if (confirmDelete) {
    return (
      <Dialog title="Delete this maintenance schedule?" width={480} onClose={() => setConfirmDelete(false)}
        footer={<><Button onClick={() => setConfirmDelete(false)} disabled={busy}>Keep it</Button><Button variant="danger" onClick={remove} loading={busy}>Delete schedule</Button></>}>
        <p>Scheduled runs for <span className="mono">{view.fqn}</span> stop. The run history is kept and you can still run operations by hand.</p>
      </Dialog>
    );
  }

  return (
    <Dialog title="Maintenance schedule" description={<span className="mono">{view.fqn}</span>} width={800} onClose={onClose}
      footer={
        <>
          {view.policy && <Button variant="danger" className="mr-auto" onClick={() => setConfirmDelete(true)} disabled={busy}>Delete schedule</Button>}
          <Button onClick={onClose} disabled={busy}>Cancel</Button>
          <Button variant="primary" onClick={save} loading={busy} disabled={invalid}>Save</Button>
        </>
      }>
      <div className="flex flex-col gap-3 pb-2">
        {table.delta ? (
          <div className="flex flex-wrap items-center gap-2 text-[var(--muted)]">
            <span>{table.num_files} files, {fmtBytes(table.size_bytes)} in total, {fmtBytes(table.avg_file_size)} on average</span>
            {table.recommend_optimize && <Badge tone="warn">Many small files: OPTIMIZE recommended</Badge>}
            {view.running && <Badge tone="info">A run is in progress</Badge>}
          </div>
        ) : <Notice tone="err">This table cannot be maintained: {table.error}</Notice>}

        <Block title="OPTIMIZE" icon={<Layers />} hue="amber" enabled={draft.optimize.enabled} onToggle={toggle("optimize")}
          description="Rewrites many small files into fewer large ones, so queries open fewer files. Z-order also sorts the data by the columns you list.">
          <CronField cron={draft.optimize.cron} zone={draft.optimize.timezone} onChange={(cron, timezone) => patch({ optimize: { ...draft.optimize, cron, timezone } })} />
          <Field label="Z-order columns (optional)" hint={table.columns.length ? `Comma separated. Columns: ${table.columns.join(", ")}. Partition columns cannot be Z-ordered.` : "Comma separated."}>
            <Input value={zText} onChange={(e) => setZText(e.target.value)} placeholder="customer_id, order_date" wrapperClassName="w-full" />
          </Field>
        </Block>

        <Block title="VACUUM" icon={<Eraser />} hue="rose" enabled={draft.vacuum.enabled} onToggle={toggle("vacuum")}
          description="Deletes data files that no version inside the retention window needs. Deleted files can no longer be read by older versions.">
          <CronField cron={draft.vacuum.cron} zone={draft.vacuum.timezone} onChange={(cron, timezone) => patch({ vacuum: { ...draft.vacuum, cron, timezone } })} />
          <div className="flex flex-wrap items-start gap-4">
            <Field label="Retention (hours)" className="w-[220px]"
              error={retentionLow ? `At least ${limits.min_retention_hours} hours` : undefined}
              hint={`Minimum ${limits.min_retention_hours} hours (7 days), the Delta default. Files newer than this are never deleted, so long queries and time travel keep working.`}>
              <Input type="number" min={limits.min_retention_hours} value={Number.isFinite(retention) ? retention : ""} invalid={retentionLow} wrapperClassName="w-full"
                onChange={(e) => patch({ vacuum: { ...draft.vacuum, retention_hours: e.target.value === "" ? NaN : Number(e.target.value) } })} />
            </Field>
            <div className="min-w-[320px] flex-1 rounded-lg border border-[var(--line)] bg-[var(--surface-2)] p-3">
              <Check checked={draft.vacuum.dry_run_first} onChange={(dry_run_first) => patch({ vacuum: { ...draft.vacuum, dry_run_first } })}><span className="font-semibold">Dry run first</span></Check>
              <p className="mt-1 text-[12px] text-[var(--muted)]">
                A VACUUM that deletes runs only after a successful dry run of this table with the same retention, made in the last {draft.vacuum.dry_run_days} days and after
                this policy was created or its retention last changed. Until then each scheduled run is itself a dry run that deletes nothing. Run now follows the same rule.
              </p>
              {draft.vacuum.dry_run_first && (
                <div className="mt-2 flex items-center gap-2 text-[12px]">
                  <span>A dry run counts for</span>
                  <Input type="number" min={1} max={limits.max_dry_run_days} value={Number.isFinite(days) ? days : ""} invalid={daysBad} wrapperClassName="w-[80px]"
                    onChange={(e) => patch({ vacuum: { ...draft.vacuum, dry_run_days: e.target.value === "" ? NaN : Number(e.target.value) } })} />
                  <span>days</span>
                </div>
              )}
              <p className="mt-2 text-[12px] text-[var(--muted)]">{vacuumNote(view, draft)}</p>
            </div>
          </div>
        </Block>

        <Block title="Checkpoint" icon={<Stamp />} hue="cyan" enabled={draft.checkpoint.enabled} onToggle={toggle("checkpoint")}
          description="Writes a checkpoint file of the table's log, so readers replay fewer commits when they open the table.">
          <CronField cron={draft.checkpoint.cron} zone={draft.checkpoint.timezone} onChange={(cron, timezone) => patch({ checkpoint: { ...draft.checkpoint, cron, timezone } })} />
        </Block>

        <section className="rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4">
          <div className="mb-2 flex items-center gap-2 font-semibold"><IconTile icon={<Bell />} hue="violet" size="sm" />Notifications</div>
          <div className="flex flex-col gap-1.5">
            <Check checked={draft.notify_on_failure} onChange={(notify_on_failure) => patch({ notify_on_failure })}>Notify the policy owner when a run fails (once per streak of identical failures)</Check>
            <Check checked={draft.notify_on_success} onChange={(notify_on_success) => patch({ notify_on_success })}>Notify the policy owner when a scheduled run succeeds</Check>
          </div>
          {view.policy && <p className="mt-2 text-[12px] text-[var(--muted)]">Owner: {view.policy.owner}. Scheduled runs act as the owner.</p>}
        </section>
      </div>
    </Dialog>
  );
}

/** Editor for one table's maintenance policy: OPTIMIZE, VACUUM and checkpoint schedules, the VACUUM safety rules and notifications. */
export default function PolicyDialog({ fqn, engine, onClose, onSaved }: { fqn: string; engine: string | null; onClose: () => void; onSaved: () => void }) {
  const view = useFetch<PolicyView>(policyUrl(fqn) + engineQuery(engine));
  if (view.data) return <Editor view={view.data} engine={engine} onClose={onClose} onSaved={onSaved} />;
  return (
    <Dialog title="Maintenance schedule" description={<span className="mono">{fqn}</span>} width={800} onClose={onClose}>
      {view.error ? <div role="alert" className="text-[var(--err)]">{view.error}</div> : <div className="flex justify-center py-10"><Spinner size={20} /></div>}
    </Dialog>
  );
}
