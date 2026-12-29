// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { CalendarClock, Info, Pause, Pencil, Play, Plus, Trash2, X } from "lucide-react";
import { api } from "@/app/lib";
import { DirectoryPicker } from "@/components/directory/DirectoryPicker";
import { Badge, Button, Chip, IconButton, IconTile, Input, Popover, Select, Spinner, toast, type BadgeTone } from "@/components/shell";
import { errorMessage, formatDate } from "@/components/workspace/ui";
import type { FilterValues, Schedule } from "./types";

type Destination = { id: string; name: string; kind: string };
type Freq = "hour" | "day" | "week" | "month";

const DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
const num = (n: number) => String(n).padStart(2, "0");
const range = (n: number) => Array.from({ length: n }, (_, i) => ({ value: String(i), label: num(i) }));
const RUN_TONE: Record<string, BadgeTone> = { success: "ok", failed: "err", running: "info", pending: "info" };
const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

function buildCron(freq: Freq, hour: number, minute: number, dow: number, dom: number): string {
  if (freq === "hour") return `${minute} * * * *`;
  if (freq === "day") return `${minute} ${hour} * * *`;
  if (freq === "week") return `${minute} ${hour} * * ${dow}`;
  return `${minute} ${hour} ${dom} * *`;
}

/** Reads a cron expression back into the simple controls when it is one this form can produce. */
function parseCron(cron: string): { freq: Freq; hour: number; minute: number; dow: number; dom: number } | null {
  const p = cron.trim().split(/\s+/);
  if (p.length !== 5 || !/^\d+$/.test(p[0])) return null;
  const minute = Number(p[0]);
  if (p[1] === "*" && p[2] === "*" && p[3] === "*" && p[4] === "*") return { freq: "hour", hour: 0, minute, dow: 1, dom: 1 };
  if (!/^\d+$/.test(p[1]) || p[3] !== "*") return null;
  const hour = Number(p[1]);
  if (p[2] === "*" && p[4] === "*") return { freq: "day", hour, minute, dow: 1, dom: 1 };
  if (p[2] === "*" && /^\d$/.test(p[4])) return { freq: "week", hour, minute, dow: Number(p[4]), dom: 1 };
  if (/^\d+$/.test(p[2]) && p[4] === "*") return { freq: "month", hour, minute, dow: 1, dom: Number(p[2]) };
  return null;
}

function ScheduleForm({ dashId, initial, destinations, pages, currentValues, onSaved, onCancel }: {
  dashId: string; initial: Schedule | null; destinations: Destination[]; pages: { id: string; name: string }[]; currentValues: FilterValues; onSaved: () => void; onCancel: () => void;
}) {
  const parsed = initial ? parseCron(initial.cron) : null;
  const now = new Date();
  const [freq, setFreq] = useState<Freq>(parsed?.freq ?? "day");
  const [hour, setHour] = useState(parsed?.hour ?? now.getHours());
  const [minute, setMinute] = useState(parsed?.minute ?? now.getMinutes());
  const [dow, setDow] = useState(parsed?.dow ?? 1);
  const [dom, setDom] = useState(parsed?.dom ?? 1);
  const [showCron, setShowCron] = useState(initial !== null && !parsed);
  const [cron, setCron] = useState(initial?.cron ?? "");
  const [tz, setTz] = useState(initial?.timezone ?? Intl.DateTimeFormat().resolvedOptions().timeZone ?? "UTC");
  const tzList = useMemo(() => {
    let zones: string[];
    try { zones = Intl.supportedValuesOf("timeZone"); } catch { zones = []; }
    return zones.includes(tz) ? zones : [tz, ...zones];
  }, [tz]);
  const [advanced, setAdvanced] = useState(initial !== null);
  const [name, setName] = useState(initial?.name ?? "");
  const [subject, setSubject] = useState(initial?.subject ?? "");
  const [useFilters, setUseFilters] = useState(initial?.use_filters ?? false);
  const [subs, setSubs] = useState<string[]>(initial?.subscribers ?? []);
  const [attachPdf, setAttachPdf] = useState(initial?.attach_pdf ?? true);
  const [pdfPages, setPdfPages] = useState<string[]>(initial?.pdf_pages ?? []);
  const [email, setEmail] = useState("");
  const [emailError, setEmailError] = useState<string | null>(null);
  const people = subs.filter((s) => s.includes("@"));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const expr = showCron ? cron : buildCron(freq, hour, minute, dow, dom);
  const autoName = freq === "hour" ? `Hourly at :${num(minute)}` : freq === "day" ? `Daily at ${num(hour)}:${num(minute)}` : freq === "week" ? `${DAYS[dow]}s at ${num(hour)}:${num(minute)}` : `Monthly on day ${dom} at ${num(hour)}:${num(minute)}`;
  const addPerson = (address: string) => { const a = address.trim(); if (a && !subs.some((s) => s.toLowerCase() === a.toLowerCase())) setSubs([...subs, a]); };
  const addEmail = () => {
    const a = email.trim();
    if (!a) return;
    if (!EMAIL.test(a)) { setEmailError("Enter a valid email address."); return; }
    addPerson(a);
    setEmail("");
    setEmailError(null);
  };
  const save = async () => {
    setBusy(true); setError(null);
    const body = { name: name.trim() || (showCron ? expr : autoName), cron: expr, timezone: tz, subject, subscribers: subs, use_filters: useFilters, filter_values: useFilters ? currentValues : {}, attach_pdf: attachPdf, pdf_pages: attachPdf ? pdfPages : [], paused: initial?.paused ?? false };
    try {
      await api(initial ? `/api/dashboards/${dashId}/schedules/${initial.id}` : `/api/dashboards/${dashId}/schedules`, { method: initial ? "PATCH" : "POST", body: JSON.stringify(body), quiet: true });
      toast.success(initial ? "Schedule updated" : "Schedule created");
      onSaved();
    } catch (e) { setError(errorMessage(e)); } finally { setBusy(false); }
  };

  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center gap-3 rounded-lg border border-[var(--accent-line)] bg-[var(--accent-bg)] p-3"><Info size={16} className="shrink-0 text-[var(--accent-text)]" />Refreshed data becomes available to all users, and subscribers are notified when each refresh finishes.</div>
      <div className="flex flex-col gap-2">
        <div className="font-semibold">Schedule</div>
        {!showCron ? (
          <div className="flex items-center gap-2">
            <span>Every</span>
            <div className="w-[180px]"><Select value={freq} onChange={setFreq} className="w-full" aria-label="Frequency" options={[{ value: "hour", label: "Hour" }, { value: "day", label: "Day" }, { value: "week", label: "Week" }, { value: "month", label: "Month" }]} /></div>
            {freq === "week" && <><span>on</span><div className="w-[150px]"><Select value={String(dow)} onChange={(v) => setDow(Number(v))} className="w-full" options={DAYS.map((d, i) => ({ value: String(i), label: d }))} aria-label="Day of week" /></div></>}
            {freq === "month" && <><span>on day</span><div className="w-[90px]"><Select value={String(dom)} onChange={(v) => setDom(Number(v))} className="w-full" options={Array.from({ length: 28 }, (_, i) => ({ value: String(i + 1), label: String(i + 1) }))} aria-label="Day of month" /></div></>}
            {freq !== "hour" && <><span>at</span><div className="w-[110px]"><Select value={String(hour)} onChange={(v) => setHour(Number(v))} className="w-full" options={range(24)} aria-label="Hour" /></div><span>:</span></>}
            {freq === "hour" && <span>at minute</span>}
            <div className="w-[110px]"><Select value={String(minute)} onChange={(v) => setMinute(Number(v))} className="w-full" options={range(60)} aria-label="Minute" /></div>
          </div>
        ) : (
          <Input value={cron} onChange={(e) => setCron(e.target.value)} placeholder="minute hour day-of-month month day-of-week" aria-label="Cron expression" className="mono" wrapperClassName="w-full" />
        )}
        <label className="flex items-center gap-2"><input type="checkbox" checked={showCron} onChange={(e) => { setShowCron(e.target.checked); if (e.target.checked && !cron) setCron(buildCron(freq, hour, minute, dow, dom)); }} className="size-4" />Show cron syntax</label>
      </div>
      <Select value={tz} onChange={setTz} className="w-full" aria-label="Time zone" options={tzList.map((z) => ({ value: z, label: z }))} />
      <div>
        <button type="button" aria-expanded={advanced} onClick={() => setAdvanced((a) => !a)} className="flex w-full cursor-pointer items-center py-1 text-left font-semibold">Advanced settings<span className="ml-auto font-normal text-[var(--accent-text)]">{advanced ? "Hide" : "Show"}</span></button>
        {advanced && (
          <div className="mt-2 flex flex-col gap-3">
            <label className="flex flex-col gap-1"><span className="font-semibold">Name</span><Input value={name} onChange={(e) => setName(e.target.value)} maxLength={200} placeholder={showCron ? expr : autoName} wrapperClassName="w-full" /></label>
            <label className="flex items-start gap-2"><input type="checkbox" checked={useFilters} onChange={(e) => setUseFilters(e.target.checked)} className="mt-0.5 size-4" /><span><span className="font-semibold">Use current filter selections</span><span className="block text-[12px] text-[var(--muted)]">Applies to the scheduled refresh</span></span></label>
            <label className="flex flex-col gap-1"><span className="font-semibold">Custom message subject</span><Input value={subject} onChange={(e) => setSubject(e.target.value)} maxLength={200} placeholder="Dashboard snapshot" wrapperClassName="w-full" /></label>
            <div className="flex flex-col gap-2"><span className="font-semibold">Subscribers</span>
              <div className="flex min-h-7 flex-wrap gap-2" aria-label="Subscribed people">
                {people.length === 0 && <span className="text-[var(--muted)]">No people subscribed yet.</span>}
                {people.map((s) => (
                  <span key={s} className="inline-flex h-7 items-center gap-1.5 rounded-full border border-[var(--accent-line)] bg-[var(--accent-bg)] pl-3 pr-1 text-[13px] text-[var(--accent-text)]">
                    <span className="max-w-[240px] truncate">{s}</span>
                    <button type="button" aria-label={`Remove ${s}`} onClick={() => setSubs(subs.filter((x) => x !== s))} className="flex size-5 cursor-pointer items-center justify-center rounded-full hover:bg-[var(--hover)]"><X size={12} /></button>
                  </span>
                ))}
              </div>
              <DirectoryPicker kinds={["user"]} label="Search people to subscribe" placeholder="Search people by name or email" onPick={(e) => addPerson(e.username ?? "")} />
              <div className="flex items-center gap-2">
                <Input value={email} onChange={(e) => { setEmail(e.target.value); setEmailError(null); }} invalid={!!emailError} type="email" aria-label="Add an email address" placeholder="Add an email address"
                  wrapperClassName="flex-1" onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); addEmail(); } }} />
                <Button icon={<Plus />} onClick={addEmail} disabled={!email.trim()}>Add</Button>
              </div>
              {emailError && <div role="alert" className="text-[12px] text-[var(--err)]">{emailError}</div>}
              <span className="text-[12px] text-[var(--muted)]">Email goes out through the workspace email destination. Anyone who can view the dashboard can also subscribe themselves.</span>
              {destinations.length === 0 ? <span className="text-[var(--muted)]">No notification destinations exist yet. Add one under Alerts to notify a channel after each refresh.</span> : (
                <div className="flex flex-wrap gap-2" aria-label="Notification destinations">
                  {destinations.map((d) => (
                    <Chip key={d.id} selected={subs.includes(d.id)} onClick={() => setSubs(subs.includes(d.id) ? subs.filter((s) => s !== d.id) : [...subs, d.id])}>{d.name}<span className="text-[12px] text-[var(--muted)]">{d.kind}</span></Chip>
                  ))}
                </div>
              )}
            </div>
            <div className="flex flex-col gap-2"><span className="font-semibold">Attachments</span>
              <label className="flex items-start gap-2"><input type="checkbox" checked={attachPdf} onChange={(e) => setAttachPdf(e.target.checked)} className="mt-0.5 size-4" /><span><span className="font-semibold">Attach a PDF snapshot to emails</span><span className="block text-[12px] text-[var(--muted)]">Email subscribers get the dashboard as a PDF. Messages to channels carry the link only.</span></span></label>
              {attachPdf && pages.length > 1 && (
                <div className="flex flex-col gap-1"><span className="text-[12px] text-[var(--muted)]">Pages in the PDF, in the order you pick them. Pick none to include every page.</span>
                  <div className="flex flex-wrap gap-2" aria-label="Pages in the PDF">
                    {pages.map((p) => (
                      <Chip key={p.id} selected={pdfPages.includes(p.id)} onClick={() => setPdfPages(pdfPages.includes(p.id) ? pdfPages.filter((x) => x !== p.id) : [...pdfPages, p.id])}>{p.name}{pdfPages.includes(p.id) && pages.length > 1 ? <span className="text-[12px] text-[var(--muted)]">{pdfPages.indexOf(p.id) + 1}</span> : null}</Chip>
                    ))}
                  </div>
                </div>
              )}
            </div>
          </div>
        )}
      </div>
      {error && <div className="text-[var(--err)]" role="alert">{error}</div>}
      <div className="flex justify-end gap-2 border-t border-[var(--divider)] pt-4"><Button onClick={onCancel}>Cancel</Button><Button variant="primary" loading={busy} disabled={!expr.trim()} onClick={save}>{initial ? "Save" : "Create"}</Button></div>
    </div>
  );
}

/** Schedule button plus the panel that lists, creates, pauses, runs and deletes the dashboard's refresh schedules. */
export default function SchedulePanel({ dashId, currentValues, pages, onCount, readOnly = false }: { dashId: string; currentValues: FilterValues; pages: { id: string; name: string }[]; onCount?: (n: number) => void; readOnly?: boolean }) {
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<Schedule[] | null>(null);
  const [destinations, setDestinations] = useState<Destination[]>([]);
  const [form, setForm] = useState<{ initial: Schedule | null } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const anchor = useRef<HTMLButtonElement>(null);

  const load = useCallback(async () => {
    try {
      const r = await api<{ schedules: Schedule[] } | Schedule[]>(`/api/dashboards/${dashId}/schedules`);
      const list = Array.isArray(r) ? r : r.schedules;
      setItems(list);
      setError(null);
      onCount?.(list.length);
    } catch (e) { setError(errorMessage(e)); setItems([]); }
  }, [dashId, onCount]);
  // eslint-disable-next-line react-hooks/set-state-in-effect -- loads the schedules when the panel mounts
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    if (!open || readOnly) return;
    api<{ destinations: Destination[] } | Destination[]>("/api/dashboards/destinations").then((r) => setDestinations(Array.isArray(r) ? r : r.destinations)).catch(() => setDestinations([]));
  }, [open, readOnly]);

  const acting = useRef(false);
  const act = async (fn: () => Promise<unknown>, done: string) => {
    if (acting.current) return; // a second click while the first request is out must not send it twice
    acting.current = true;
    try { await fn(); toast.success(done); await load(); } catch (e) { toast.error(e); } finally { acting.current = false; }
  };
  const showForm = readOnly ? null : (form ?? (items !== null && items.length === 0 ? { initial: null } : null));
  const close = () => { setOpen(false); setForm(null); };

  return (
    <>
      <Button ref={anchor} variant="ghost" icon={<CalendarClock />} aria-haspopup="dialog" aria-expanded={open} className="relative" onClick={() => setOpen((o) => !o)}>
        {readOnly ? "Subscribe" : "Schedule"}{items && items.length > 0 && <span className="absolute right-1 top-1 size-1.5 rounded-full bg-[var(--accent-3)] shadow-[0_0_8px_var(--accent-3)]" aria-label={`${items.length} schedules`} />}
      </Button>
      <Popover anchorRef={anchor} open={open} onClose={close} align="end" className="max-h-[calc(100vh-120px)] w-[770px] max-w-[calc(100vw-16px)] overflow-auto p-4" label="Schedule">
        <h2 className="mb-3 flex items-center gap-2 text-[16px] font-semibold"><IconTile icon={<CalendarClock />} hue="amber" size="sm" />{showForm ? (showForm.initial ? "Edit schedule" : "Add schedule") : "Schedules"}</h2>
        {items === null && <div className="flex justify-center py-6"><Spinner size={20} /></div>}
        {error && <div className="mb-3 text-[var(--err)]" role="alert">{error}</div>}
        {items !== null && showForm && (
          <ScheduleForm dashId={dashId} initial={showForm.initial} destinations={destinations} pages={pages} currentValues={currentValues} onCancel={() => { if (items.length === 0) close(); else setForm(null); }} onSaved={() => { setForm(null); load(); }} />
        )}
        {items !== null && !showForm && (
          <div className="flex flex-col">
            {items.map((s) => (
              <div key={s.id} className="flex items-center gap-3 border-b border-[var(--divider)] py-2">
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2"><span className="truncate font-semibold">{s.name}</span>{s.paused && <Badge tone="warn">Paused</Badge>}{s.last_run && <Badge tone={RUN_TONE[s.last_run.status] ?? "neutral"}>{s.last_run.status}</Badge>}</div>
                  <div className="truncate text-[12px] text-[var(--muted)]">
                    <span className="mono">{s.cron}</span> {s.timezone}{!s.paused && s.next_run_at ? ` Next run ${formatDate(s.next_run_at)}` : ""}
                    {s.last_run?.end_time ? ` Last run ${formatDate(s.last_run.end_time)}` : ""}
                  </div>
                  {s.last_run?.error && <div className="truncate text-[12px] text-[var(--err)]" title={s.last_run.error}>{s.last_run.error}</div>}
                </div>
                <Button size="sm" variant={s.subscribed ? "primary" : "default"} aria-pressed={s.subscribed}
                  onClick={() => act(() => api(`/api/dashboards/${dashId}/schedules/${s.id}/subscription`, { method: s.subscribed ? "DELETE" : "PUT", quiet: true }), s.subscribed ? "Unsubscribed" : "Subscribed")}>{s.subscribed ? "Subscribed" : "Subscribe"}</Button>
                {!readOnly && <>
                  <IconButton label="Run now" icon={<Play />} onClick={() => act(async () => { await api(`/api/dashboards/${dashId}/schedules/${s.id}/run`, { method: "POST" }); window.setTimeout(load, 2500); }, "Schedule run started")} />
                  <IconButton label={s.paused ? "Resume" : "Pause"} icon={s.paused ? <Play /> : <Pause />} onClick={() => act(() => api(`/api/dashboards/${dashId}/schedules/${s.id}`, { method: "PATCH", body: JSON.stringify({ paused: !s.paused }) }), s.paused ? "Schedule resumed" : "Schedule paused")} />
                  <IconButton label="Edit" icon={<Pencil />} onClick={() => setForm({ initial: s })} />
                  <IconButton label="Delete" icon={<Trash2 />} onClick={() => act(() => api(`/api/dashboards/${dashId}/schedules/${s.id}`, { method: "DELETE" }), "Schedule deleted")} />
                </>}
              </div>
            ))}
            {!readOnly && <div className="pt-3"><Button icon={<Plus />} onClick={() => setForm({ initial: null })}>Add schedule</Button></div>}
            {items.length === 0 && <div className="text-[var(--muted)]">No schedules yet.</div>}
          </div>
        )}
      </Popover>
    </>
  );
}
