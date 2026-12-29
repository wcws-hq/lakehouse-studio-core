// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useState } from "react";
import { Check, ChevronDown, ChevronRight, CircleAlert, Info } from "lucide-react";
import { api } from "@/app/lib";
import { Button, Dialog, Input, Select, toast } from "@/components/shell";
import { DAYS, DEFAULT_SCHEDULE, HOUR_STEPS, MINUTE_STEPS, buildCron, parseCron, zoneLabel, type Builder, type Every } from "./cron";
import { Segmented } from "./ui";
import { ErrorBox } from "./extra";
import type { Draft } from "./draft";
import type { Job, Meta } from "./types";

type TriggerType = "none" | "scheduled" | "file_arrival" | "continuous";

const pad = (n: number) => String(n).padStart(2, "0");
const label = "mb-1 font-semibold";

function Radio({ checked, onChange, children }: { checked: boolean; onChange: () => void; children: React.ReactNode }) {
  return (
    <label className="flex h-7 cursor-pointer items-center gap-2">
      <input type="radio" checked={checked} onChange={onChange} className="size-4 accent-[var(--accent)]" />
      {children}
    </label>
  );
}

/** Add, change or remove the job's trigger: scheduled (interval or cron), file arrival, or continuous. */
export function TriggersDialog({ job, meta, onSave, onClose }: {
  job: Job; meta: Meta; onSave: (patch: Partial<Draft>) => Promise<void>; onClose: () => void;
}) {
  const initialType: TriggerType = job.schedule ? "scheduled" : job.file_arrival ? "file_arrival" : job.continuous ? "continuous" : "none";
  const localZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const defaultZone = meta.timezones.includes(localZone) ? localZone : "UTC";

  const [type, setType] = useState<TriggerType>(initialType);
  const [paused, setPaused] = useState(job.schedule?.paused ?? job.file_arrival?.paused ?? job.continuous?.paused ?? false);
  const [cron, setCron] = useState(job.schedule?.cron ?? buildCron(DEFAULT_SCHEDULE));
  const [zone, setZone] = useState(job.schedule?.timezone ?? defaultZone);
  const parsed = useMemo(() => parseCron(cron), [cron]);
  const [showCron, setShowCron] = useState(job.schedule ? parseCron(job.schedule.cron) === null : false);
  const [path, setPath] = useState(job.file_arrival?.path ?? "");
  const [minInterval, setMinInterval] = useState(job.file_arrival?.min_interval_seconds ?? 60);
  const [wait, setWait] = useState(job.file_arrival?.wait_seconds ?? 0);
  const [advanced, setAdvanced] = useState(false);
  const [test, setTest] = useState<{ ok: boolean; text: string } | null>(null);
  const [testing, setTesting] = useState(false);
  const [preview, setPreview] = useState<{ key: string; next: number[] | null; error: string | null } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const builder: Builder = parsed ?? { ...DEFAULT_SCHEDULE };
  const setBuilder = (b: Builder) => setCron(buildCron(b));
  const kind = parsed?.kind ?? "schedule";
  const hasFailureAlert = job.notifications.destinations.some((d) => d.events.includes("failure"));

  const previewKey = `${cron.trim()}|${zone}`;
  useEffect(() => {
    if (type !== "scheduled") return;
    let alive = true;
    const t = setTimeout(() => {
      api<{ next: number[] }>("/api/jobs/schedule/preview", { method: "POST", quiet: true, body: JSON.stringify({ cron, timezone: zone, count: 5 }) })
        .then((r) => { if (alive) setPreview({ key: previewKey, next: r.next, error: null }); })
        .catch((e: Error) => { if (alive) setPreview({ key: previewKey, next: null, error: e.message }); });
    }, 300);
    return () => { alive = false; clearTimeout(t); };
  }, [type, cron, zone, previewKey]);
  const shownPreview = preview && preview.key === previewKey ? preview : null;

  async function testPath() {
    setTesting(true); setTest(null);
    try {
      const r = await api<{ ok: boolean; files: number; error: string | null }>("/api/jobs/file-arrival/check", { method: "POST", quiet: true, body: JSON.stringify({ path }) });
      setTest({ ok: r.ok, text: r.ok ? `The directory is readable and holds ${r.files} file${r.files === 1 ? "" : "s"}. Only files that appear after you save count as arrivals.` : (r.error ?? "Cannot read this directory") });
    } catch (e) { setTest({ ok: false, text: (e as Error).message }); }
    setTesting(false);
  }

  async function save() {
    if (type === "file_arrival" && !path.trim()) { setError("Enter the directory to watch."); return; }
    if (type === "scheduled" && !cron.trim()) { setError("Enter a cron expression."); return; }
    setBusy(true); setError(null);
    try {
      await onSave({
        schedule: type === "scheduled" ? { cron, timezone: zone, paused } : null,
        continuous: type === "continuous" ? { paused } : null,
        file_arrival: type === "file_arrival" ? { path, min_interval_seconds: minInterval, wait_seconds: wait, paused } : null,
      });
      toast.success("Trigger saved");
      onClose();
    } catch (e) { toast.error(e); setBusy(false); }
  }

  const zones = meta.timezones.includes(zone) ? meta.timezones : [zone, ...meta.timezones];
  const showStatus = type !== "none";

  return (
    <Dialog title="Schedules & Triggers" width={880} onClose={onClose}
      footer={
        <>
          {type === "file_arrival" && <Button className="mr-auto" onClick={testPath} loading={testing} disabled={!path.trim()}>Test trigger</Button>}
          <Button onClick={onClose} disabled={busy}>Cancel</Button>
          <Button variant="primary" onClick={save} loading={busy}>Save</Button>
        </>
      }>
      <div className="space-y-5 pb-2">
        {showStatus && (
          <div>
            <div className={label}>Trigger Status</div>
            <Radio checked={!paused} onChange={() => setPaused(false)}>Active</Radio>
            <Radio checked={paused} onChange={() => setPaused(true)}>Paused</Radio>
          </div>
        )}

        <div>
          <div className={label}>Trigger type</div>
          <Select<TriggerType> className="w-[332px]" value={type} onChange={(v) => { setType(v); setError(null); }}
            options={[
              { value: "none", label: "None (manual)" }, { value: "scheduled", label: "Scheduled" },
              { value: "file_arrival", label: "File arrival" }, { value: "continuous", label: "Continuous" },
            ]} />
        </div>

        {type === "scheduled" && (
          <>
            <div>
              <div className={label}>Schedule type</div>
              <Segmented<"interval" | "schedule"> label="Schedule type" value={kind} options={[{ value: "interval", label: "Interval" }, { value: "schedule", label: "Schedule" }]}
                onChange={(k) => setBuilder(k === "interval" ? { kind: "interval", unit: "hour", n: 1 } : { ...DEFAULT_SCHEDULE })} />
            </div>

            {builder.kind === "interval" ? (
              <div>
                <div className={label}>Periodic</div>
                <div className="flex items-center gap-3">
                  <span className="font-semibold">Every</span>
                  <Select<string> className="w-[360px]" value={String(builder.n)} onChange={(n) => setBuilder({ ...builder, n: Number(n) })}
                    options={(builder.unit === "minute" ? MINUTE_STEPS : HOUR_STEPS).map((n) => ({ value: String(n), label: String(n) }))} />
                  <Select<string> className="w-[420px]" value={builder.unit}
                    onChange={(unit) => setBuilder({ kind: "interval", unit: unit === "minute" ? "minute" : "hour", n: 1 })}
                    options={[{ value: "minute", label: "Minute" }, { value: "hour", label: "Hour" }]} />
                </div>
                <div className="mt-1 text-[12px] text-[var(--muted)]">Intervals are aligned to the clock, for example every 15 minutes runs at :00, :15, :30 and :45.</div>
              </div>
            ) : (
              <div>
                <div className={label}>Schedule</div>
                <div className="flex flex-wrap items-center gap-3">
                  <span className="font-semibold">Every</span>
                  <Select<Every> className="w-[160px]" value={builder.every} disabled={showCron}
                    onChange={(every) => setBuilder({ ...builder, every })} options={[
                      { value: "hour", label: "Hour" }, { value: "day", label: "Day" }, { value: "week", label: "Week" }, { value: "month", label: "Month" },
                    ]} />
                  {builder.every === "week" && (
                    <Select<string> className="w-[140px]" value={String(builder.dow)} disabled={showCron} onChange={(d) => setBuilder({ ...builder, dow: Number(d) })}
                      options={DAYS.map((d, i) => ({ value: String(i), label: d }))} />
                  )}
                  {builder.every === "month" && (
                    <Select<string> className="w-[100px]" value={String(builder.dom)} disabled={showCron} onChange={(d) => setBuilder({ ...builder, dom: Number(d) })}
                      options={Array.from({ length: 31 }, (_, i) => ({ value: String(i + 1), label: `Day ${i + 1}` }))} />
                  )}
                  {builder.every !== "hour" && (
                    <>
                      <span className="font-semibold">at</span>
                      <Select<string> className="w-[84px] min-w-0" value={String(builder.hour)} disabled={showCron} onChange={(h) => setBuilder({ ...builder, hour: Number(h) })}
                        options={Array.from({ length: 24 }, (_, i) => ({ value: String(i), label: pad(i) }))} />
                      <span>:</span>
                    </>
                  )}
                  {builder.every === "hour" && <span className="font-semibold">at minute</span>}
                  <Select<string> className="w-[84px] min-w-0" value={String(builder.minute)} disabled={showCron} onChange={(m) => setBuilder({ ...builder, minute: Number(m) })}
                    options={Array.from({ length: 60 }, (_, i) => ({ value: String(i), label: pad(i) }))} />
                  <Select<string> className="min-w-[280px] flex-1" value={zone} onChange={setZone} options={zones.map((z) => ({ value: z, label: zoneLabel(z) }))} />
                </div>
                <label className="mt-2 flex h-7 cursor-pointer items-center gap-2">
                  <input type="checkbox" checked={showCron || parsed === null} disabled={parsed === null} onChange={(e) => setShowCron(e.target.checked)} className="size-4 accent-[var(--accent)]" />
                  Show cron syntax
                </label>
                {(showCron || parsed === null) && (
                  <div className="mt-1">
                    <Input className="mono" wrapperClassName="w-[360px]" aria-label="Cron expression" spellCheck={false} value={cron} onChange={(e) => setCron(e.target.value)} />
                    <div className="mt-1 text-[12px] text-[var(--muted)]">{cron.trim().split(/\s+/).length >= 6 ? "Quartz: second minute hour day-of-month month day-of-week [year], with ? in one of the two day fields" : "minute hour day-of-month month day-of-week, or six or seven Quartz fields starting with the second"}</div>
                  </div>
                )}
              </div>
            )}

            <div>
              <div className={label}>Next 5 runs{paused ? " (if resumed)" : ""}</div>
              {shownPreview?.error ? <div className="text-[var(--err)]">{shownPreview.error}</div>
                : shownPreview?.next ? (
                  <ul className="space-y-0.5 text-[var(--muted)]">
                    {shownPreview.next.map((t) => (
                      <li key={t}>{new Date(t).toLocaleString(undefined, { weekday: "short", month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit", timeZone: zone })}</li>
                    ))}
                  </ul>
                ) : <div className="text-[var(--muted)]">Loading...</div>}
            </div>
          </>
        )}

        {type === "file_arrival" && (
          <>
            {!hasFailureAlert && (
              <div className="flex items-start gap-3 rounded-lg border border-[var(--accent-line)] bg-[var(--accent-bg)] px-3 py-3">
                <Info size={16} className="mt-0.5 shrink-0 text-[var(--accent-text)]" />
                <span className="font-medium">This job does not have any failure notifications. Consider adding a notification destination to alert you if runs fail.</span>
              </div>
            )}
            <p>File arrival triggers watch a directory on this server. A run starts when new or changed files appear there. Files that already exist when you save do not count.</p>
            <div>
              <div className={label}>Storage location</div>
              <Input aria-label="Directory to watch" className="mono" wrapperClassName="w-full" value={path} placeholder="/absolute/path/to/directory" onChange={(e) => { setPath(e.target.value); setTest(null); }} />
              {test && (
                <div className={`mt-2 flex items-start gap-2 ${test.ok ? "text-[var(--ok)]" : "text-[var(--err)]"}`}>
                  {test.ok ? <Check size={16} className="mt-0.5 shrink-0" /> : <CircleAlert size={16} className="mt-0.5 shrink-0" />}{test.text}
                </div>
              )}
              {job.trigger_state?.last_error && <div className="mt-2 text-[var(--err)]">The last check failed: {job.trigger_state.last_error}</div>}
            </div>
            <div>
              <button type="button" onClick={() => setAdvanced((a) => !a)} className="flex w-full cursor-pointer items-center justify-between py-1 font-semibold">
                Advanced {advanced ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
              </button>
              {advanced && (
                <div className="mt-2 space-y-3">
                  <div>
                    <div className={label}>Minimum time between triggers in seconds</div>
                    <Input type="number" min={0} wrapperClassName="w-[200px]" value={minInterval} onChange={(e) => setMinInterval(Math.max(0, Number(e.target.value) || 0))} />
                  </div>
                  <div>
                    <div className={label}>Wait after last change in seconds</div>
                    <Input type="number" min={0} wrapperClassName="w-[200px]" value={wait} onChange={(e) => setWait(Math.max(0, Number(e.target.value) || 0))} />
                    <div className="mt-1 text-[12px] text-[var(--muted)]">A run starts only after the directory has stopped changing for this long.</div>
                  </div>
                </div>
              )}
            </div>
          </>
        )}

        {type === "continuous" && (
          <p>A continuous job ensures that there is always one active run. A new run is created as soon as the previous one finished (due to failure or success) or when there are none. After repeated failures new runs are delayed, up to five minutes.</p>
        )}

        {error && <ErrorBox>{error}</ErrorBox>}
      </div>
    </Dialog>
  );
}
