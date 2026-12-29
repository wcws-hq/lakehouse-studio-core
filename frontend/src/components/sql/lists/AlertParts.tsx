// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import { CalendarClock } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, Input, Popover, Select, toast, type BadgeTone, type Hue } from "@/components/shell";
import { DAYS, DEFAULT_SCHEDULE, HOUR_STEPS, MINUTE_STEPS, buildCron, describeSchedule, parseCron, zoneLabel, type Builder, type Every } from "@/components/jobs/cron";
import { Segmented } from "@/components/jobs/ui";
import { fullDate } from "../format";
import { CHECK } from "./ListParts";
import type { Evaluation } from "./types";
import type { AlertState } from "../types";

const TONE: Record<AlertState, BadgeTone> = { UNKNOWN: "neutral", OK: "ok", TRIGGERED: "err", ERROR: "warn" };
export const STATE_LABEL: Record<AlertState, string> = { UNKNOWN: "Unknown", OK: "OK", TRIGGERED: "Triggered", ERROR: "Error" };
export const STATE_HUE: Record<AlertState, Hue> = { UNKNOWN: "blue", OK: "emerald", TRIGGERED: "rose", ERROR: "amber" };
const STATE_COLOR: Record<AlertState, string> = { UNKNOWN: "var(--faint)", OK: "var(--ok)", TRIGGERED: "var(--err)", ERROR: "var(--warn)" };

/** Alert state as a compact badge. An alert that never ran, or whose query returned no rows and is set to treat that as unknown, is "Unknown". */
export function StateBadge({ state }: { state: AlertState }) {
  return <Badge tone={TONE[state]} dot>{STATE_LABEL[state]}</Badge>;
}

/** One bar per evaluation, oldest on the left, colored by the state it ended in. */
export function EvaluationStrip({ evaluations }: { evaluations: Evaluation[] }) {
  const recent = evaluations.slice(0, 60).reverse();
  if (recent.length < 2) return null;
  return (
    <div role="img" aria-label={`State of the last ${recent.length} evaluations, oldest first`} className="flex h-6 items-stretch gap-[3px]">
      {recent.map((e) => (
        <span key={e.id} title={`${STATE_LABEL[e.state]}, ${fullDate(e.evaluated_at)}`} className="w-1.5 rounded-full opacity-90 hover:opacity-100"
          style={{ background: STATE_COLOR[e.state], boxShadow: e.state === "OK" || e.state === "UNKNOWN" ? undefined : `0 0 8px -2px ${STATE_COLOR[e.state]}` }} />
      ))}
    </div>
  );
}

export type ScheduleValue = { cron: string | null; timezone: string };

const pad = (n: number) => String(n).padStart(2, "0");
let zoneCache: string[] | null = null;

/** "Schedule" button with its Edit schedule popover: a cron schedule in a time zone, built from pickers or typed as cron syntax. `onSave` with a null cron means manual runs only. */
export function ScheduleButton({ cron, timezone, paused, onSave, variant = "default", disabled, title }: {
  cron: string | null; timezone: string; paused?: boolean; onSave: (s: ScheduleValue) => Promise<void> | void; variant?: "default" | "ghost"; disabled?: boolean; title?: string;
}) {
  const [open, setOpen] = useState(false);
  const [manual, setManual] = useState(cron === null);
  const [expr, setExpr] = useState(cron ?? buildCron(DEFAULT_SCHEDULE));
  const [zone, setZone] = useState(timezone);
  const [showCron, setShowCron] = useState(false);
  const [zones, setZones] = useState<string[]>(zoneCache ?? []);
  const [preview, setPreview] = useState<{ key: string; next: number[] | null; error: string | null } | null>(null);
  const [busy, setBusy] = useState(false);
  const anchor = useRef<HTMLButtonElement>(null);
  const parsed = useMemo(() => parseCron(expr), [expr]);
  const builder: Builder = parsed ?? { ...DEFAULT_SCHEDULE };
  const setBuilder = (b: Builder) => setExpr(buildCron(b));
  const kind = parsed?.kind ?? "schedule";

  function show() {
    setManual(cron === null);
    setExpr(cron ?? buildCron(DEFAULT_SCHEDULE));
    setZone(timezone);
    setShowCron(cron !== null && parseCron(cron) === null);
    setPreview(null);
    setOpen(true);
    if (zoneCache === null) {
      api<{ timezones: string[] }>("/api/alerts/schedule/timezones", { quiet: true }).then((r) => { zoneCache = r.timezones; setZones(r.timezones); }).catch(() => setZones([]));
    }
  }

  const previewKey = `${expr.trim()}|${zone}`;
  useEffect(() => {
    if (!open || manual) return;
    let alive = true;
    const t = setTimeout(() => {
      api<{ next: number[] }>("/api/alerts/schedule/preview", { method: "POST", quiet: true, body: JSON.stringify({ cron: expr, timezone: zone, count: 3 }) })
        .then((r) => { if (alive) setPreview({ key: previewKey, next: r.next, error: null }); })
        .catch((e: Error) => { if (alive) setPreview({ key: previewKey, next: null, error: e.message }); });
    }, 300);
    return () => { alive = false; clearTimeout(t); };
  }, [open, manual, expr, zone, previewKey]);
  const shown = preview && preview.key === previewKey ? preview : null;

  async function save() {
    if (!manual && shown?.error) return;
    setBusy(true);
    try { await onSave({ cron: manual ? null : expr.trim(), timezone: zone }); setOpen(false); } catch (e) { toast.error(e); }
    setBusy(false);
  }

  const zoneOptions = (zones.includes(zone) ? zones : [zone, ...zones]).map((z) => ({ value: z, label: zoneLabel(z) }));
  return (
    <>
      <Button ref={anchor} variant={variant} icon={<CalendarClock />} onClick={() => (open ? setOpen(false) : show())} aria-expanded={open} disabled={disabled} title={title}>Schedule</Button>
      <Popover anchorRef={anchor} open={open} onClose={() => setOpen(false)} align="end" className="p-4" style={{ width: 460, maxWidth: "calc(100vw - 24px)" }}>
        <h2 className="text-[16px] font-semibold leading-6">Edit schedule</h2>
        <p className="mt-0.5 text-[var(--muted)]">Run the alert on a schedule, or only when you start it yourself. Only scheduled runs send notifications.</p>
        <label className="mt-4 flex cursor-pointer items-center gap-2">
          <input type="checkbox" checked={manual} onChange={(e) => setManual(e.target.checked)} className={CHECK} />Run manually only
        </label>
        <div className={manual ? "pointer-events-none opacity-50" : undefined} aria-disabled={manual}>
          <div className="mt-3">
            <Segmented<"interval" | "schedule"> label="Schedule type" value={kind} options={[{ value: "interval", label: "Interval" }, { value: "schedule", label: "Schedule" }]}
              onChange={(k) => { setBuilder(k === "interval" ? { kind: "interval", unit: "hour", n: 1 } : { ...DEFAULT_SCHEDULE }); setShowCron(false); }} />
          </div>
          {builder.kind === "interval" ? (
            <div className="mt-3 flex flex-wrap items-center gap-2">
              <span className="font-semibold">Every</span>
              <Select<string> className="w-[96px]" aria-label="Every" value={String(builder.n)} disabled={showCron} onChange={(n) => setBuilder({ ...builder, n: Number(n) })}
                options={(builder.unit === "minute" ? MINUTE_STEPS : HOUR_STEPS).map((n) => ({ value: String(n), label: String(n) }))} />
              <Select<string> className="w-[120px]" aria-label="Interval unit" value={builder.unit} disabled={showCron}
                onChange={(unit) => setBuilder({ kind: "interval", unit: unit === "minute" ? "minute" : "hour", n: 1 })}
                options={[{ value: "minute", label: "Minutes" }, { value: "hour", label: "Hours" }]} />
            </div>
          ) : (
            <div className="mt-3 flex flex-wrap items-center gap-2">
              <span className="font-semibold">Every</span>
              <Select<Every> className="w-[110px]" aria-label="Every" value={builder.every} disabled={showCron} onChange={(every) => setBuilder({ ...builder, every })}
                options={[{ value: "hour", label: "Hour" }, { value: "day", label: "Day" }, { value: "week", label: "Week" }, { value: "month", label: "Month" }]} />
              {builder.every === "week" && (
                <Select<string> className="w-[130px]" aria-label="Day of week" value={String(builder.dow)} disabled={showCron} onChange={(d) => setBuilder({ ...builder, dow: Number(d) })}
                  options={DAYS.map((d, i) => ({ value: String(i), label: d }))} />
              )}
              {builder.every === "month" && (
                <Select<string> className="w-[100px]" aria-label="Day of month" value={String(builder.dom)} disabled={showCron} onChange={(d) => setBuilder({ ...builder, dom: Number(d) })}
                  options={Array.from({ length: 31 }, (_, i) => ({ value: String(i + 1), label: `Day ${i + 1}` }))} />
              )}
              <span className="font-semibold">{builder.every === "hour" ? "at minute" : "at"}</span>
              {builder.every !== "hour" && (
                <>
                  <Select<string> className="w-[76px] min-w-0" aria-label="Hour" value={String(builder.hour)} disabled={showCron} onChange={(h) => setBuilder({ ...builder, hour: Number(h) })}
                    options={Array.from({ length: 24 }, (_, i) => ({ value: String(i), label: pad(i) }))} />
                  <span>:</span>
                </>
              )}
              <Select<string> className="w-[76px] min-w-0" aria-label="Minute" value={String(builder.minute)} disabled={showCron} onChange={(m) => setBuilder({ ...builder, minute: Number(m) })}
                options={Array.from({ length: 60 }, (_, i) => ({ value: String(i), label: pad(i) }))} />
            </div>
          )}
          <div className="mt-3"><Select<string> className="w-full" aria-label="Time zone" value={zone} onChange={setZone} options={zoneOptions} /></div>
          <label className="mt-2 flex h-7 cursor-pointer items-center gap-2">
            <input type="checkbox" checked={showCron || parsed === null} disabled={parsed === null} onChange={(e) => setShowCron(e.target.checked)} className={CHECK} />Show cron syntax
          </label>
          {(showCron || parsed === null) && (
            <div className="mt-1">
              <Input className="mono" wrapperClassName="w-full" aria-label="Cron expression" spellCheck={false} value={expr} onChange={(e) => setExpr(e.target.value)} />
              <div className="mt-1 text-[12px] text-[var(--muted)]">minute hour day-of-month month day-of-week, or Quartz with a leading second field (at least 10 seconds apart), for example 0 0 9 * * ?</div>
            </div>
          )}
          <div className="mt-3">
            <div className="mb-1 font-semibold">Next runs{paused ? " (when resumed)" : ""}</div>
            {shown?.error ? <div role="alert" className="text-[var(--err)]">{shown.error}</div>
              : shown?.next ? (
                <ul className="space-y-0.5 text-[var(--muted)]">
                  {shown.next.map((t) => <li key={t}>{new Date(t).toLocaleString(undefined, { weekday: "short", month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit", timeZone: zone })}</li>)}
                </ul>
              ) : <div className="text-[var(--muted)]">Loading...</div>}
          </div>
        </div>
        <div className="mt-4 flex justify-end gap-2 border-t border-[var(--divider)] pt-4">
          <Button onClick={() => setOpen(false)}>Cancel</Button>
          <Button variant="primary" onClick={save} loading={busy} disabled={!manual && (shown === null || shown.error !== null)}>Save</Button>
        </div>
      </Popover>
    </>
  );
}

/** "Manual", or the schedule in words with its time zone, "(paused)" when the schedule is off. */
export const scheduleText = (cron: string | null, timezone: string, paused: boolean) =>
  (cron === null ? "Manual" : `${describeSchedule({ cron, timezone, paused })}${paused ? " (paused)" : ""}`);
