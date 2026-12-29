// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Calendar, Power } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, Dialog, EmptyState, Field, IconTile, Input, Select, Skeleton, toast } from "@/components/shell";
import { draftFromJob, toPayload, withDefaults } from "@/components/jobs/draft";
import type { Job, Schedule } from "@/components/jobs/types";
import { ShortcutRow } from "@/components/help/ShortcutsHost";
import { SHORTCUT_GROUPS } from "@/components/help/shortcuts";
import type { ParamMap } from "./types";

export function RenameVizDialog({ initialName, onSave, onClose }: { initialName: string; onSave: (name: string) => void; onClose: () => void }) {
  const [name, setName] = useState(initialName);
  return (
    <Dialog title="Rename visualization" onClose={onClose} width={400} footer={(
      <>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" disabled={!name.trim()} onClick={() => onSave(name.trim())}>Rename</Button>
      </>
    )}>
      <Input autoFocus aria-label="Visualization name" value={name} onChange={(e) => setName(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter" && name.trim()) onSave(name.trim()); }} wrapperClassName="w-full" />
    </Dialog>
  );
}

export function StartComputeDialog({ name, busy, onStart, onCancel, onOther }: { name: string; busy: boolean; onStart: () => void; onCancel: () => void; onOther: () => void }) {
  return (
    <Dialog title="Start compute resource?" onClose={onCancel} width={560} footer={(
      <>
        <Button variant="link" onClick={onOther} disabled={busy} className="mr-auto">Select a different compute resource</Button>
        <Button onClick={onCancel} disabled={busy}>Cancel</Button>
        <Button variant="primary" loading={busy} onClick={onStart} data-autofocus>Start, attach and run</Button>
      </>
    )}>
      <div className="flex items-start gap-3">
        <IconTile icon={<Power />} hue="amber" size="lg" glow />
        <p className="pt-1"><strong>{name}</strong> is currently stopped. Start it and attach to it to run your query?</p>
      </div>
    </Dialog>
  );
}

type Frequency = "hourly" | "daily" | "weekly" | "cron";
const DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
const FREQUENCIES: { value: Frequency; label: string }[] = [{ value: "hourly", label: "Every hour" }, { value: "daily", label: "Every day" }, { value: "weekly", label: "Every week" }, { value: "cron", label: "Custom cron expression" }];

type Fields = { freq: Frequency; minute: string; time: string; day: string; cron: string };
const pad = (n: number | string) => String(n).padStart(2, "0");

function cronOf(f: Fields): string {
  const [hh, mm] = f.time.split(":").map((n) => Number(n) || 0);
  if (f.freq === "hourly") return `${Number(f.minute) || 0} * * * *`;
  if (f.freq === "daily") return `${mm} ${hh} * * *`;
  if (f.freq === "weekly") return `${mm} ${hh} * * ${f.day}`;
  return f.cron.trim();
}

/** The form fields that produce `cron`; anything that is not one of the simple shapes opens as a custom expression. */
function fieldsOf(cron: string): Fields {
  const custom: Fields = { freq: "cron", minute: "0", time: "08:00", day: "1", cron };
  const p = cron.trim().split(/\s+/);
  if (p.length !== 5 || !/^\d+$/.test(p[0]) || Number(p[0]) > 59) return custom;
  if (p[1] === "*" && p.slice(2).every((x) => x === "*")) return { ...custom, freq: "hourly", minute: p[0] };
  if (!/^\d+$/.test(p[1]) || Number(p[1]) > 23 || p[2] !== "*" || p[3] !== "*") return custom;
  const time = `${pad(p[1])}:${pad(p[0])}`;
  if (p[4] === "*") return { ...custom, freq: "daily", time };
  return /^[0-6]$/.test(p[4]) ? { ...custom, freq: "weekly", time, day: p[4] } : custom;
}

const describe = (s: Schedule | null) => (s ? `${s.cron} (${s.timezone})` : "No schedule");

/** The jobs that run this saved query on a schedule: add, change (including taking the SQL and parameter values from the editor again), pause and delete them. */
export function ScheduleDialog({ queryId, name, statement, engine, params, onClose }: { queryId: string; name: string; statement: string; engine: string; params: ParamMap; onClose: () => void }) {
  const [jobs, setJobs] = useState<Job[] | null>(null);
  const [editing, setEditing] = useState<Job | "new" | null>(null);
  const [deleting, setDeleting] = useState<Job | null>(null);
  const [jobName, setJobName] = useState("");
  const [fields, setFields] = useState<Fields>(() => fieldsOf("0 8 * * *"));
  const [zone, setZone] = useState("UTC");
  const [refresh, setRefresh] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    const all = await api<Job[]>("/api/jobs");
    setJobs(all.filter((j) => j.tasks.some((t) => t.type === "sql" && t.config.query_id === queryId)));
  }, [queryId]);
  // eslint-disable-next-line react-hooks/set-state-in-effect -- initial load of this query's jobs
  useEffect(() => { load().catch((e: Error) => setError(e.message)); }, [load]);

  const expr = cronOf(fields);
  const set = (patch: Partial<Fields>) => setFields((f) => ({ ...f, ...patch }));

  function open(job: Job | "new") {
    setZone(job === "new" ? Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC" : job.schedule?.timezone ?? "UTC");
    setFields(fieldsOf(job === "new" || !job.schedule ? "0 8 * * *" : job.schedule.cron));
    setJobName(job === "new" ? `Query: ${name}`.slice(0, 200) : job.name);
    setRefresh(job === "new");
    setEditing(job);
  }

  /** Runs one change and reloads the list; a failure is shown as a toast and the dialog stays open. */
  async function attempt(change: () => Promise<void>): Promise<boolean> {
    setBusy(true);
    try { await change(); await load(); return true; } catch (e) { toast.error(e); return false; } finally { setBusy(false); }
  }

  const save = () => attempt(async () => {
    if (editing === "new") {
      await api("/api/jobs", { method: "POST", body: JSON.stringify({
        name: jobName.trim(), description: `Scheduled from the SQL editor query "${name}"`, kind: "job",
        tasks: [{ task_key: "query", type: "sql", config: { statement, engine, query_id: queryId, params } }],
        schedule: { cron: expr, timezone: zone.trim(), paused: false },
      }) });
      toast.success("Schedule created");
    } else if (editing) {
      const draft = draftFromJob(withDefaults(editing));
      const tasks = refresh ? draft.tasks.map((t) => (t.type === "sql" && t.config.query_id === queryId ? { ...t, config: { ...t.config, statement, engine, params } } : t)) : draft.tasks;
      await api(`/api/jobs/${editing.id}`, { method: "PUT", body: JSON.stringify(toPayload({ ...draft, name: jobName.trim(), tasks, schedule: { cron: expr, timezone: zone.trim(), paused: editing.schedule?.paused ?? false } })) });
      toast.success("Schedule saved");
    }
  }).then((ok) => { if (ok) setEditing(null); });

  const togglePause = (job: Job) => attempt(async () => {
    if (!job.schedule) return;
    await api(`/api/jobs/${job.id}`, { method: "PUT", body: JSON.stringify(toPayload({ ...draftFromJob(withDefaults(job)), schedule: { ...job.schedule, paused: !job.schedule.paused } })) });
    toast.success(job.schedule.paused ? "Schedule resumed" : "Schedule paused");
  });

  const remove = () => attempt(async () => {
    if (!deleting) return;
    await api(`/api/jobs/${deleting.id}`, { method: "DELETE" });
    toast.success("Schedule deleted");
  }).then((ok) => { if (ok) setDeleting(null); });

  const valid = jobName.trim() !== "" && expr !== "" && zone.trim() !== "";
  const title = editing === "new" ? "New schedule" : editing ? "Edit schedule" : deleting ? "Delete schedule" : "Schedules";

  return (
    <Dialog title={title} onClose={onClose} width={560} footer={editing ? (
      <>
        <Button onClick={() => setEditing(null)}>Cancel</Button>
        <Button variant="primary" loading={busy} disabled={!valid} onClick={() => void save()}>{editing === "new" ? "Create schedule" : "Save schedule"}</Button>
      </>
    ) : deleting ? (
      <>
        <Button onClick={() => setDeleting(null)}>Cancel</Button>
        <Button variant="danger" loading={busy} onClick={() => void remove()}>Delete schedule</Button>
      </>
    ) : (
      <>
        <Button onClick={onClose}>Close</Button>
        <Button variant="primary" disabled={jobs === null} onClick={() => open("new")}>Add schedule</Button>
      </>
    )}>
      {error && <div className="mb-3 text-[var(--err)]" role="alert">{error}</div>}
      {deleting && <p>Delete the job <strong>{deleting.name}</strong>? Its run history is deleted with it. The saved query is not changed.</p>}
      {!editing && !deleting && (
        jobs === null ? <div role="status" aria-label="Loading schedules" className="flex flex-col gap-2"><Skeleton className="h-14 w-full" /><Skeleton className="h-14 w-full" /></div>
          : jobs.length === 0 ? <EmptyState compact art="list" title="No schedules yet" description={`Add a schedule to run "${name}" on a regular basis.`} />
          : jobs.map((j) => (
            <div key={j.id} className="mb-2 flex items-center gap-3 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-3 py-2.5">
              <IconTile icon={<Calendar />} hue={j.schedule?.paused ? "amber" : "emerald"} size="md" />
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <Link href={`/jobs/${j.id}`} className="truncate font-medium text-[var(--accent-text)] hover:underline">{j.name}</Link>
                  {j.schedule && <Badge tone={j.schedule.paused ? "warn" : "ok"} dot>{j.schedule.paused ? "Paused" : "Active"}</Badge>}
                </div>
                <div className="mono truncate text-[12px] text-[var(--muted)]">{describe(j.schedule)}{j.next_run_at && !j.schedule?.paused ? `, next run ${new Date(j.next_run_at).toLocaleString()}` : ""}</div>
              </div>
              <Button size="sm" onClick={() => open(j)}>Edit</Button>
              {j.schedule && <Button size="sm" disabled={busy} onClick={() => void togglePause(j)}>{j.schedule.paused ? "Resume" : "Pause"}</Button>}
              <Button size="sm" variant="danger" onClick={() => setDeleting(j)}>Delete</Button>
            </div>
          ))
      )}
      {editing && (
        <div className="flex flex-col gap-4">
          <Field label="Job name"><Input value={jobName} onChange={(e) => setJobName(e.target.value)} maxLength={200} wrapperClassName="w-full" /></Field>
          <Field label="Run">
            <Select aria-label="Run" value={fields.freq} onChange={(freq) => set({ freq })} options={FREQUENCIES} className="w-full" />
          </Field>
          {fields.freq === "hourly" && <Field label="At minute"><Input type="number" min={0} max={59} value={fields.minute} onChange={(e) => set({ minute: e.target.value })} wrapperClassName="w-full" /></Field>}
          {(fields.freq === "daily" || fields.freq === "weekly") && <Field label="At time"><Input type="time" value={fields.time} onChange={(e) => set({ time: e.target.value })} wrapperClassName="w-full" /></Field>}
          {fields.freq === "weekly" && <Field label="On"><Select aria-label="Day of the week" value={fields.day} onChange={(day) => set({ day })} options={DAYS.map((d, i) => ({ value: String(i), label: d }))} className="w-full" /></Field>}
          {fields.freq === "cron" && <Field label="Cron expression" hint="minute hour day-of-month month day-of-week"><Input value={fields.cron} onChange={(e) => set({ cron: e.target.value })} className="mono" wrapperClassName="w-full" /></Field>}
          <Field label="Time zone"><Input value={zone} onChange={(e) => setZone(e.target.value)} wrapperClassName="w-full" /></Field>
          {editing === "new" ? (
            <p className="text-[var(--muted)]">Creates a job with one SQL task that runs the statement shown in the editor on the engine this tab uses, with the parameter values currently in the parameter bar. The statement is copied, so later edits need a schedule update.</p>
          ) : (
            <label className="flex cursor-pointer items-start gap-2">
              <input type="checkbox" checked={refresh} onChange={(e) => setRefresh(e.target.checked)} className="mt-0.5 size-4 accent-[var(--accent)]" />
              <span>Use the SQL, engine and parameter values from the editor<span className="block text-[var(--muted)]">Otherwise the job keeps the statement it already has.</span></span>
            </label>
          )}
        </div>
      )}
    </Dialog>
  );
}

const SQL_SHORTCUTS = SHORTCUT_GROUPS.find((g) => g.id === "sql");

/** The SQL editor part of the shared shortcut list (components/help/shortcuts.ts). */
export function ShortcutsDialog({ onClose }: { onClose: () => void }) {
  return (
    <Dialog title="Keyboard shortcuts" onClose={onClose} width={640} description={SQL_SHORTCUTS?.note} footer={<Button onClick={onClose}>Close</Button>}>
      {SQL_SHORTCUTS?.shortcuts.map((s) => <ShortcutRow key={`${s.label}:${s.keys.join()}`} s={s} />)}
    </Dialog>
  );
}
