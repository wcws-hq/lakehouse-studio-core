// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type ReactNode } from "react";
import { Bell, Braces, CalendarClock, Check, ChevronDown, Copy, GitBranch, Info, Pencil, Plus, SlidersHorizontal, Tag, Trash2, User, X } from "lucide-react";
import { Badge, Button, IconButton, IconTile, Input, TextArea, copyText, cx, toast, type Hue } from "@/components/shell";
import { retrySummary } from "@/components/retry/RetryPolicyEditor";
import { describeSchedule } from "./cron";
import { without } from "./draft";
import { GitPushTrigger } from "./GitPushTrigger";
import { NotificationsDialog, type Destination } from "./NotificationsDialog";
import { ParametersDialog } from "./ParametersDialog";
import { computeName } from "./computeTarget";
import { TriggersDialog } from "./TriggersDialog";
import { fmtTime, useFetch } from "./ui";
import { jobDefaultPolicy } from "./retryAdapter";
import { RunAsControl } from "./RunAs";
import { RetryDefaultDialog } from "./RetryDefaultDialog";
import type { Draft } from "./draft";
import type { Job, Meta } from "./types";

function Section({ title, icon, hue, defaultOpen = true, children, last }: { title: string; icon: ReactNode; hue: Hue; defaultOpen?: boolean; children: ReactNode; last?: boolean }) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <section className={cx("px-4 py-3.5", !last && "border-b border-[var(--divider)]")}>
      <button type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)} className="flex w-full cursor-pointer items-center gap-2.5 text-left font-semibold">
        <IconTile icon={icon} hue={hue} size="sm" />
        <span className="flex-1">{title}</span>
        <ChevronDown size={16} className={cx("text-[var(--muted)] transition-transform", !open && "-rotate-90")} />
      </button>
      {open && <div className="mt-3 pl-[34px]">{children}</div>}
    </section>
  );
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[137px_minmax(0,1fr)] items-start gap-x-2 py-1">
      <div className="pt-0.5 text-[var(--muted)]">{label}</div>
      <div className="min-w-0 break-words">{children}</div>
    </div>
  );
}

function triggerSummary(job: Job): { kind: string; text: string; paused: boolean; extra?: string } | null {
  if (job.schedule) {
    return { kind: "Scheduled", text: describeSchedule(job.schedule), paused: job.schedule.paused,
      extra: !job.schedule.paused && job.next_run_at ? `Next run: ${fmtTime(job.next_run_at)}` : undefined };
  }
  if (job.file_arrival) {
    const s = job.trigger_state;
    return { kind: "File arrival", text: job.file_arrival.path, paused: job.file_arrival.paused,
      extra: s?.last_error ? `Last check failed: ${s.last_error}` : s?.last_fired ? `Last triggered: ${fmtTime(s.last_fired)}` : "Waiting for new files" };
  }
  if (job.continuous) return { kind: "Continuous", text: "Always one active run", paused: job.continuous.paused };
  return null;
}

function Description({ job, onSave }: { job: Job; onSave: (patch: Partial<Draft>) => Promise<void> }) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(job.description);
  const [busy, setBusy] = useState(false);
  async function save() {
    setBusy(true);
    try { await onSave({ description: text }); setEditing(false); toast.success("Description saved"); } catch (e) { toast.error(e); }
    setBusy(false);
  }
  if (editing) {
    return (
      <div className="space-y-2">
        <TextArea autoFocus value={text} onChange={(e) => setText(e.target.value)} className="min-h-[72px]" />
        <div className="flex gap-2"><Button size="sm" variant="primary" onClick={save} loading={busy}>Save</Button><Button size="sm" onClick={() => { setEditing(false); setText(job.description); }}>Cancel</Button></div>
      </div>
    );
  }
  return job.description ? (
    <div className="flex items-start gap-2"><span className="min-w-0 flex-1 whitespace-pre-wrap">{job.description}</span>
      <IconButton label="Edit description" size="sm" icon={<Pencil />} onClick={() => { setText(job.description); setEditing(true); }} /></div>
  ) : <Button size="sm" onClick={() => setEditing(true)}>Add description</Button>;
}

function Tags({ job, onSave }: { job: Job; onSave: (patch: Partial<Draft>) => Promise<void> }) {
  const [adding, setAdding] = useState(false);
  const [key, setKey] = useState("");
  const [value, setValue] = useState("");
  const [error, setError] = useState<string | null>(null);
  const entries = Object.entries(job.tags);
  const asList = (tags: Record<string, string>) => Object.entries(tags).map(([k, v]) => ({ key: k, value: v }));
  async function add() {
    if (!key.trim()) { setError("Enter a tag key."); return; }
    try { await onSave({ tags: asList({ ...job.tags, [key.trim()]: value }) }); setAdding(false); setKey(""); setValue(""); setError(null); toast.success("Tag added"); } catch (e) { toast.error(e); }
  }
  async function remove(k: string) {
    const rest = without(job.tags, k);
    try { await onSave({ tags: asList(rest) }); toast.success("Tag removed"); } catch (e) { toast.error(e); }
  }
  return (
    <div className="space-y-2">
      {entries.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {entries.map(([k, v]) => (
            <Badge key={k} className="max-w-full gap-1 pr-1">
              <span className="truncate">{v ? `${k}: ${v}` : k}</span>
              <button type="button" aria-label={`Remove tag ${k}`} onClick={() => remove(k)} className="flex shrink-0 cursor-pointer rounded text-[var(--muted)] hover:text-[var(--text)]"><X /></button>
            </Badge>
          ))}
        </div>
      )}
      {adding ? (
        <div className="space-y-2">
          <div className="flex gap-2">
            <Input aria-label="Tag key" autoFocus placeholder="Key" wrapperClassName="min-w-0 flex-1" value={key} onChange={(e) => setKey(e.target.value)} />
            <Input aria-label="Tag value" placeholder="Value (optional)" wrapperClassName="min-w-0 flex-1" value={value} onChange={(e) => setValue(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") void add(); }} />
          </div>
          {error && <div className="text-[12px] text-[var(--err)]">{error}</div>}
          <div className="flex gap-2"><Button size="sm" variant="primary" icon={<Check />} onClick={add}>Add</Button><Button size="sm" onClick={() => { setAdding(false); setError(null); }}>Cancel</Button></div>
        </div>
      ) : <Button size="sm" icon={<Plus />} onClick={() => setAdding(true)}>Add tag</Button>}
    </div>
  );
}

/** Right-hand panel of the job page: details, trigger, parameters, tags, notifications and advanced settings. */
export function JobSidebar({ job, meta, onSave, onJobChange }: { job: Job; meta: Meta; onSave: (patch: Partial<Draft>) => Promise<void>; onJobChange: (job: Job) => void }) {
  const [dialog, setDialog] = useState<"trigger" | "parameters" | "notifications" | "retry" | null>(null);
  const destinations = useFetch<Destination[]>(job.notifications.destinations.length ? "/api/settings/notification-destinations" : null);
  const trigger = triggerSummary(job);
  const close = () => setDialog(null);

  const compute = [...new Set(job.tasks.map((t) => computeName(t.config.run_on, meta)))];

  async function run(fn: () => Promise<void>, done: string) {
    try { await fn(); toast.success(done); } catch (e) { toast.error(e); }
  }

  return (
    <aside className="h-full overflow-auto" aria-label="Job settings">
      <fieldset disabled={!job.can_manage} className="m-0 min-w-0 border-0 p-0">
      <Section title="Job details" icon={<Info />} hue="blue">
        <Row label="Job ID">
          <span className="inline-flex items-center gap-1">{job.id}
            <IconButton label="Copy job ID" size="sm" icon={<Copy />} onClick={() => void copyText(String(job.id), "ID")} />
          </span>
        </Row>
        <Row label="Creator"><span className="inline-flex items-center gap-1.5"><User size={16} className="text-[var(--muted)]" />{job.created_by ?? "-"}</span></Row>
        <Row label="Run as">
          <RunAsControl job={job} options={meta.run_as_options} onChange={onJobChange} />
          {!job.run_as && <div className="mt-0.5 text-[12px] text-[var(--muted)]">Scheduled and triggered runs use the owner, {job.owner}.</div>}
        </Row>
        <Row label="Description"><Description job={job} onSave={onSave} /></Row>
        <Row label="Compute">{compute.length ? compute.join(", ") : <span className="text-[var(--muted)]">No tasks yet</span>}</Row>
      </Section>

      <Section title="Schedules & Triggers" icon={<CalendarClock />} hue="cyan">
        {trigger ? (
          <div className="space-y-2">
            <div className="flex items-center gap-2 font-semibold">{trigger.kind}{trigger.paused ? <Badge tone="warn">Paused</Badge> : <Badge tone="ok">Active</Badge>}</div>
            <div className="break-all">{trigger.text}</div>
            {trigger.extra && <div className="text-[var(--muted)]">{trigger.extra}</div>}
            <div className="flex flex-wrap gap-2">
              <Button size="sm" onClick={() => setDialog("trigger")}>Edit trigger</Button>
              <Button size="sm" onClick={() => run(() => onSave({
                schedule: job.schedule && { ...job.schedule, paused: !job.schedule.paused },
                continuous: job.continuous && { paused: !job.continuous.paused },
                file_arrival: job.file_arrival && { ...job.file_arrival, paused: !job.file_arrival.paused },
              }), trigger.paused ? "Trigger resumed" : "Trigger paused")}>{trigger.paused ? "Resume" : "Pause"}</Button>
              <IconButton label="Delete trigger" size="sm" icon={<Trash2 />} onClick={() => run(() => onSave({ schedule: null, continuous: null, file_arrival: null }), "Trigger deleted")} />
            </div>
          </div>
        ) : <Button icon={<Plus />} size="sm" onClick={() => setDialog("trigger")}>Add trigger</Button>}
      </Section>

      <Section title="Git push trigger" icon={<GitBranch />} hue="emerald" defaultOpen={false}>
        <GitPushTrigger jobId={job.id} />
      </Section>

      <Section title="Job parameters" icon={<Braces />} hue="violet">
        {job.parameters.length === 0 ? <p className="mb-2 text-[var(--muted)]">No job parameters are defined for this job</p> : (
          <dl className="mb-2 space-y-1">
            {job.parameters.map((p) => <div key={p.name} className="flex gap-2"><dt className="mono shrink-0 text-[12px]">{p.name}</dt><dd className="mono min-w-0 break-all text-[12px] text-[var(--muted)]">{p.default || "(empty)"}</dd></div>)}
          </dl>
        )}
        <Button size="sm" onClick={() => setDialog("parameters")}>Edit parameters</Button>
      </Section>

      <Section title="Tags" icon={<Tag />} hue="amber"><Tags job={job} onSave={onSave} /></Section>

      <Section title="Job notifications" icon={<Bell />} hue="rose">
        {job.notifications.destinations.length === 0 ? <p className="mb-2 text-[var(--muted)]">No notifications</p> : (
          <ul className="mb-2 space-y-1">
            {job.notifications.destinations.map((d) => (
              <li key={d.destination_id}><span className="font-semibold">{destinations.data?.find((x) => x.id === d.destination_id)?.name ?? "Destination"}</span>
                <span className="text-[var(--muted)]"> on {d.events.join(", ")}</span></li>
            ))}
          </ul>
        )}
        <Button size="sm" onClick={() => setDialog("notifications")}>Edit notifications</Button>
      </Section>

      <Section title="Advanced settings" icon={<SlidersHorizontal />} hue="blue" defaultOpen={false} last>
        <Row label="Maximum concurrent runs">
          <Input type="number" aria-label="Maximum concurrent runs" min={1} max={10} wrapperClassName="w-24" defaultValue={job.max_concurrent} key={job.max_concurrent}
            onBlur={(e) => {
              const n = Math.min(10, Math.max(1, Math.floor(Number(e.target.value)) || 1));
              if (n !== job.max_concurrent) void run(() => onSave({ max_concurrent: n }), `Maximum concurrent runs set to ${n}`);
            }} />
          <div className="mt-1 text-[12px] text-[var(--muted)]">A run that would exceed this is skipped.</div>
        </Row>
        <Row label="Timeout">
          <Input type="number" aria-label="Job timeout in seconds" min={0} max={86400} wrapperClassName="w-32" placeholder="No timeout" defaultValue={job.timeout_seconds || ""} key={job.timeout_seconds}
            onBlur={(e) => {
              const n = Math.min(86400, Math.max(0, Math.floor(Number(e.target.value)) || 0));
              if (n !== job.timeout_seconds) void run(() => onSave({ timeout_seconds: n }), n ? `Timeout set to ${n} seconds` : "Timeout removed");
            }} />
          <div className="mt-1 text-[12px] text-[var(--muted)]">Seconds before a run is stopped. Blank or 0 means no limit.</div>
        </Row>
        <Row label="Default retry policy">
          <div className="mb-1.5">{job.default_retry ? retrySummary(jobDefaultPolicy(job.default_retry)) : "No default: tasks that inherit it do not retry."}</div>
          <Button size="sm" onClick={() => setDialog("retry")}>Edit retry policy</Button>
        </Row>
      </Section>
      </fieldset>

      {dialog === "trigger" && <TriggersDialog job={job} meta={meta} onSave={onSave} onClose={close} />}
      {dialog === "retry" && <RetryDefaultDialog job={job} onSave={onSave} onClose={close} />}
      {dialog === "parameters" && <ParametersDialog job={job} onSave={onSave} onClose={close} />}
      {dialog === "notifications" && <NotificationsDialog job={job} onSave={onSave} onClose={close} />}
    </aside>
  );
}
