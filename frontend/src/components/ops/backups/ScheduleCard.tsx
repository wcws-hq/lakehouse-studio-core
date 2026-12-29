// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { CalendarClock } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { Check, fmtTime, Toggle } from "@/components/admin/ui";
import { Button, Field, IconTile, Input, Select, toast } from "@/components/shell";
import { PassphraseFields } from "./BackupDialog";
import type { Schedule } from "./types";

export default function ScheduleCard({ schedule, canManage, onSaved }: { schedule: Schedule; canManage: boolean; onSaved: () => void }) {
  const [form, setForm] = useState(schedule);
  const [passphrase, setPassphrase] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const set = <K extends keyof Schedule>(k: K, v: Schedule[K]) => setForm((f) => ({ ...f, [k]: v }));

  const changingPassphrase = form.encrypt && (!schedule.passphrase_set || passphrase.length > 0);
  const valid = form.retention_count >= 1 && form.retention_count <= 365
    && (form.mode === "interval" ? form.interval_hours >= 1 && form.interval_hours <= 720 : /^([01]\d|2[0-3]):[0-5]\d$/.test(form.daily_time))
    && (!changingPassphrase || (passphrase.length >= 8 && passphrase === confirm));

  async function save() {
    setBusy(true);
    try {
      const saved = await api<Schedule>("/api/backups/schedule", { method: "PUT", body: JSON.stringify({
        enabled: form.enabled, mode: form.mode, interval_hours: form.interval_hours, daily_time: form.daily_time, retention_count: form.retention_count,
        include_delta: form.include_delta, encrypt: form.encrypt, passphrase: passphrase || null }) });
      setForm(saved);
      setPassphrase("");
      setConfirm("");
      toast.success("Backup schedule saved");
      onSaved();
    } catch { /* the api helper already showed the failure */ }
    setBusy(false);
  }

  return (
    <section aria-label="Backup schedule" className="rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-5">
      <div className="flex items-start gap-3">
        <IconTile icon={<CalendarClock />} hue="blue" size="lg" />
        <div className="min-w-0 flex-1">
          <h2 className="text-[16px] font-semibold leading-6">Schedule and retention</h2>
          <p className="text-[var(--muted)]">
            Scheduled backups never include secrets. Without a passphrase they are not encrypted.
            {form.enabled && schedule.next_run_at && ` Next run: ${fmtTime(schedule.next_run_at)}.`}
          </p>
        </div>
        <Toggle checked={form.enabled} label="Scheduled backups" disabled={!canManage} onChange={(v) => set("enabled", v)} />
      </div>
      <div className="mt-4 grid gap-4 md:grid-cols-2">
        <Field label="Run">
          <Select value={form.mode} disabled={!canManage} onChange={(v) => set("mode", v)} options={[
            { value: "interval", label: "Every N hours" }, { value: "daily", label: "Once a day at a fixed time (UTC)" }]} />
        </Field>
        {form.mode === "interval" ? (
          <Field label="Interval in hours" hint="Between 1 and 720.">
            <Input type="number" min={1} max={720} disabled={!canManage} value={form.interval_hours} onChange={(e) => set("interval_hours", Number(e.target.value))} />
          </Field>
        ) : (
          <Field label="Time of day (UTC)" hint="For example 02:30.">
            <Input type="time" disabled={!canManage} value={form.daily_time} onChange={(e) => set("daily_time", e.target.value)} />
          </Field>
        )}
        <Field label="Backups to keep" hint="The oldest manual and scheduled backups beyond this number are deleted after each successful backup. The newest one is never deleted.">
          <Input type="number" min={1} max={365} disabled={!canManage} value={form.retention_count} onChange={(e) => set("retention_count", Number(e.target.value))} />
        </Field>
        <div className="grid content-start gap-3 pt-6">
          <Check checked={form.include_delta} disabled={!canManage} onChange={(v) => set("include_delta", v)}>Include Delta tables, vector indexes, Git repositories and volumes</Check>
          <Check checked={form.encrypt} disabled={!canManage} onChange={(v) => set("encrypt", v)}>Encrypt scheduled backups with a stored passphrase</Check>
        </div>
      </div>
      {form.encrypt && canManage && (
        <div className="mt-4 max-w-[420px]">
          <p className="mb-2 text-[12px] text-[var(--muted)]">
            The passphrase is stored encrypted on this server so unattended backups can run. It is never shown again{schedule.passphrase_set ? "; leave the fields empty to keep the current one" : ""}.
          </p>
          <PassphraseFields passphrase={passphrase} confirm={confirm} onPassphrase={setPassphrase} onConfirm={setConfirm}
            placeholder={schedule.passphrase_set ? "A passphrase is stored" : undefined} />
        </div>
      )}
      {canManage && <div className="mt-4 flex justify-end"><Button variant="primary" loading={busy} disabled={!valid} onClick={save}>Save schedule</Button></div>}
    </section>
  );
}
