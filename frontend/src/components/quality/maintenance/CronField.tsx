// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useState } from "react";
import { api } from "@/app/lib";
import { Input, Select } from "@/components/shell";
import { buildCron, describeSchedule } from "@/components/jobs/cron";

const PRESETS = [
  { label: "Every 5 minutes", cron: buildCron({ kind: "interval", unit: "minute", n: 5 }) },
  { label: "Every 15 minutes", cron: buildCron({ kind: "interval", unit: "minute", n: 15 }) },
  { label: "Every hour", cron: buildCron({ kind: "interval", unit: "hour", n: 1 }) },
  { label: "Every day at 02:00", cron: buildCron({ kind: "schedule", every: "day", minute: 0, hour: 2, dow: 1, dom: 1 }) },
  { label: "Every Sunday at 03:00", cron: buildCron({ kind: "schedule", every: "week", minute: 0, hour: 3, dow: 0, dom: 1 }) },
  { label: "First of the month at 03:00", cron: buildCron({ kind: "schedule", every: "month", minute: 0, hour: 3, dow: 1, dom: 1 }) },
];
const CUSTOM = "custom";

function useZones(current: string): string[] {
  return useMemo(() => {
    let zones: string[] = [];
    try { zones = Intl.supportedValuesOf("timeZone"); } catch { zones = []; }
    const all = new Set(["UTC", ...zones]);
    all.add(current);
    return [...all];
  }, [current]);
}

/**
 * A cron expression (preset or typed, five fields, same syntax as the job scheduler), a time zone, and a preview of the next runs from the
 * job scheduler's own preview endpoint, so what is shown is what the maintenance scheduler will do.
 */
export default function CronField({ cron, zone, onChange }: { cron: string; zone: string; onChange: (cron: string, zone: string) => void }) {
  const zones = useZones(zone);
  const [preview, setPreview] = useState<{ key: string; next: number[] | null; error: string | null } | null>(null);
  const key = `${cron.trim()}|${zone}`;
  const complete = cron.trim().split(/\s+/).length === 5;

  useEffect(() => {
    if (!complete) return;
    let alive = true;
    const timer = setTimeout(() => {
      api<{ next: number[] }>("/api/jobs/schedule/preview", { method: "POST", quiet: true, body: JSON.stringify({ cron, timezone: zone, count: 3 }) })
        .then((r) => { if (alive) setPreview({ key, next: r.next, error: null }); })
        .catch((e: Error) => { if (alive) setPreview({ key, next: null, error: e.message }); });
    }, 300);
    return () => { alive = false; clearTimeout(timer); };
  }, [cron, zone, key, complete]);
  const shown = complete && preview && preview.key === key ? preview : null;
  const preset = PRESETS.find((p) => p.cron === cron.trim())?.cron ?? CUSTOM;

  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <Select value={preset} onChange={(v) => { if (v !== CUSTOM) onChange(v, zone); }} aria-label="Schedule preset" className="w-[230px]"
          options={[...PRESETS.map((p) => ({ value: p.cron, label: p.label })), { value: CUSTOM, label: "Custom cron" }]} />
        <Input value={cron} onChange={(e) => onChange(e.target.value, zone)} placeholder="minute hour day month weekday" aria-label="Cron expression"
          className="mono" wrapperClassName="w-[210px]" invalid={shown?.error != null} />
        <Select value={zone} onChange={(v) => onChange(cron, v)} aria-label="Time zone" className="w-[220px]" options={zones.map((z) => ({ value: z, label: z }))} />
      </div>
      <div className="min-h-5 text-[12px] text-[var(--muted)]">
        {!complete ? "A cron expression has five fields: minute, hour, day of month, month and weekday."
          : shown?.error ? <span className="text-[var(--err)]">{shown.error}</span>
          : shown?.next ? <>{describeSchedule({ cron, timezone: zone, paused: false })}. Next runs: {shown.next.map((n) => new Date(n).toLocaleString()).join(", ")}</>
          : "Checking the schedule"}
      </div>
    </div>
  );
}
