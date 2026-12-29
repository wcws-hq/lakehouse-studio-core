// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { Button, Dialog, Field, Input, Select, toast } from "@/components/shell";
import { Check } from "@/components/admin/ui";
import CronField from "../maintenance/CronField";
import { Notice, send } from "../shared";
import type { TableRef } from "@/components/catalog/api";
import { profileUrl, type Config, type Mode, type Options } from "./types";

type Form = { mode: Mode; timestamp_column: string; granularity: string; sample_rows: string; cron: string; timezone: string; scheduled: boolean; enabled: boolean };

const MODE_OPTIONS = [
  { value: "snapshot", label: "Snapshot: the whole table each time" },
  { value: "time_series", label: "Time series: the last complete window" },
];

function initial(config: Config | null, options: Options): Form {
  return {
    mode: config?.mode ?? "snapshot", timestamp_column: config?.timestamp_column ?? options.time_columns[0] ?? "", granularity: config?.granularity ?? "1_day",
    sample_rows: String(config?.sample_rows ?? options.limits.default_sample_rows), cron: config?.cron ?? "0 2 * * *", timezone: config?.timezone ?? "UTC",
    scheduled: config ? config.cron !== null : false, enabled: config?.enabled ?? true,
  };
}

/** Set up or change the profile of one table: what to measure, how many rows to read at most, and an optional schedule. The run happens as the table's owner. */
export default function SettingsDialog({ table, config, options, onClose, onSaved }: { table: TableRef; config: Config | null; options: Options; onClose: () => void; onSaved: () => void }) {
  const [f, setF] = useState<Form>(() => initial(config, options));
  const [busy, setBusy] = useState(false);
  const running = useRef(false);
  const set = (patch: Partial<Form>) => setF((cur) => ({ ...cur, ...patch }));
  const { limits } = options;
  const rows = Number(f.sample_rows);
  const rowsError = f.sample_rows.trim() === "" || !Number.isInteger(rows) || rows < limits.min_sample_rows || rows > limits.max_sample_rows
    ? `Use a whole number from ${limits.min_sample_rows.toLocaleString()} to ${limits.max_sample_rows.toLocaleString()}.` : undefined;
  const noTime = f.mode === "time_series" && options.time_columns.length === 0;
  const cronMissing = f.scheduled && f.cron.trim() === "";
  const valid = !rowsError && !noTime && !cronMissing && (f.mode === "snapshot" || (f.timestamp_column !== "" && f.granularity !== ""));

  async function save() {
    if (running.current || !valid) return;
    running.current = true;
    setBusy(true);
    try {
      await send("PUT", profileUrl(table), {
        mode: f.mode, timestamp_column: f.mode === "time_series" ? f.timestamp_column : null, granularity: f.mode === "time_series" ? f.granularity : null, sample_rows: rows,
        cron: f.scheduled ? f.cron.trim() : null, timezone: f.timezone, enabled: f.enabled,
      });
      toast.success(config ? "Profile settings saved" : "Profile created");
      onSaved();
    } catch { /* api() already showed the server's message */ } finally { running.current = false; setBusy(false); }
  }

  return (
    <Dialog title={config ? "Profile settings" : "Set up a data profile"} onClose={onClose} width={560} dismissOnBackdrop={!busy}
      description="A profile measures every column of the table each time it runs, so a change in the data shows up as drift."
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" loading={busy} disabled={!valid} onClick={() => void save()}>{config ? "Save" : "Create profile"}</Button></>}>
      <div className="flex flex-col gap-4">
        <Field label="Type of profile">
          <Select value={f.mode} onChange={(mode) => set({ mode: mode as Mode })} options={MODE_OPTIONS} className="w-full" aria-label="Type of profile" />
        </Field>
        {f.mode === "time_series" && (
          noTime ? <Notice tone="warn">This table has no date or timestamp column, so it can only be profiled as a snapshot.</Notice> : (
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="Timestamp column" hint="Rows are grouped by this column. Times without a zone are read as UTC.">
                <Select value={f.timestamp_column} onChange={(timestamp_column) => set({ timestamp_column })} className="w-full" aria-label="Timestamp column"
                  options={(options.time_columns.includes(f.timestamp_column) || !f.timestamp_column ? options.time_columns : [f.timestamp_column, ...options.time_columns]).map((c) => ({ value: c, label: c }))} />
              </Field>
              <Field label="Window size" hint="Each run measures the last complete window.">
                <Select value={f.granularity} onChange={(granularity) => set({ granularity })} options={options.granularities} className="w-full" aria-label="Window size" />
              </Field>
            </div>
          )
        )}
        <Field label="Most rows to read" hint="A larger table or window is sampled, and the run says so." error={rowsError}>
          <Input type="number" inputMode="numeric" min={limits.min_sample_rows} max={limits.max_sample_rows} value={f.sample_rows} invalid={!!rowsError}
            onChange={(e) => set({ sample_rows: e.target.value })} wrapperClassName="w-full sm:w-[220px]" />
        </Field>
        <div className="flex flex-col gap-2">
          <Check checked={f.scheduled} onChange={(scheduled) => set({ scheduled })}>Refresh on a schedule</Check>
          {f.scheduled ? (
            <>
              <CronField cron={f.cron} zone={f.timezone} onChange={(cron, timezone) => set({ cron, timezone })} />
              <Check checked={f.enabled} onChange={(enabled) => set({ enabled })}>Schedule is on</Check>
              <div className="text-[12px] text-[var(--muted)]">Runs are at least {limits.min_interval_minutes} minutes apart and happen as the table owner. A run that is not finished within {Math.round(limits.run_timeout_seconds / 60)} minutes is stopped.</div>
            </>
          ) : <div className="text-[12px] text-[var(--muted)]">Without a schedule the profile only runs when you press Run now.</div>}
        </div>
      </div>
    </Dialog>
  );
}
