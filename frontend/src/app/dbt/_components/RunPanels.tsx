// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import { ChevronDown, ChevronUp, CircleAlert, CircleCheck, CircleDashed, CircleSlash, Copy, Download, Flag, Play } from "lucide-react";
import { API, api } from "@/app/lib";
import { useHasPermission } from "@/components/auth/session";
import { Badge, Button, EmptyState, IconButton, SearchInput, Spinner, StatusDot, Table, Tabs, copyText, cx, toast, type Column } from "@/components/shell";
import { StatusBadge, fmtDuration, fmtTime, statusOf } from "@/components/jobs/ui";
import { levelOf, parseEvents, phasesOf, type NodeEvent } from "./events";
import { ACTIVE, RUN_DENIED, runLabel, type DbtRun, type NodeResult } from "./types";

export type RunView = "results" | "events" | "logs";

/** Streams one run over SSE: it replays the stored log of a finished run and tails a live one. Mount it with `key={run.id}`. The stream needs code.execute (the log holds compiled SQL and row values), so without it nothing is requested. */
function useRunStream(initial: DbtRun, readable: boolean, onDone?: () => void) {
  const [run, setRun] = useState(initial);
  const [lines, setLines] = useState<string[]>([]);
  const [progress, setProgress] = useState(initial.summary.progress ?? { done: 0, total: 0 });
  const done = useRef(onDone);
  useEffect(() => { done.current = onDone; });
  useEffect(() => {
    if (!readable) return;
    // EventSource would reconnect by itself but replay the log from the start; reconnect by hand from the line already shown.
    let es: EventSource | null = null;
    let retry: number | undefined;
    let finished = false;
    let next = 0;
    let failures = 0;
    const open = () => {
      const source = new EventSource(`${API}/api/dbt/runs/${initial.id}/stream?start=${next}`);
      es = source;
      source.addEventListener("log", (e) => {
        const d = JSON.parse((e as MessageEvent).data) as { lines: string[]; next: number };
        failures = 0;
        next = d.next;
        setLines((prev) => [...prev, ...d.lines]);
      });
      source.addEventListener("status", (e) => {
        const d = JSON.parse((e as MessageEvent).data);
        failures = 0;
        setProgress(d.progress);
        setRun((r) => ({ ...r, status: d.status }));
      });
      source.addEventListener("done", (e) => { finished = true; source.close(); setRun(JSON.parse((e as MessageEvent).data)); done.current?.(); });
      source.onerror = () => {
        source.close();
        if (!finished && ++failures < 20) retry = window.setTimeout(open, 1500);
      };
    };
    open();
    return () => { finished = true; es?.close(); window.clearTimeout(retry); };
  }, [initial.id, readable]);
  return { run, lines, progress };
}

function Progress({ done, total }: { done: number; total: number }) {
  if (!total) return null;
  return (
    <div className="flex items-center gap-2">
      <div className="h-1.5 w-32 overflow-hidden rounded-full bg-[var(--tag-bg)]"><div className="h-full rounded-full bg-[image:var(--grad-primary)] transition-all" style={{ width: `${Math.round((done / total) * 100)}%` }} /></div>
      <span className="text-[var(--muted)]">{done} of {total}</span>
    </div>
  );
}

function useClock(active: boolean) {
  const [now, setNow] = useState(0);
  useEffect(() => {
    if (!active) return;
    const id = setInterval(() => setNow(Date.now()), 500);
    return () => clearInterval(id);
  }, [active]);
  return now;
}

// ---------------------------------------------------------------- results

function TimeBar({ seconds, max }: { seconds: number | null; max: number }) {
  if (seconds == null) return <span className="text-[var(--muted)]">-</span>;
  return (
    <div className="flex items-center gap-2">
      <span className="w-14 shrink-0 tabular-nums">{seconds.toFixed(2)}s</span>
      <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-[var(--tag-bg)]"><div className="h-full rounded-full bg-[image:var(--grad-primary)]" style={{ width: `${Math.max(3, (seconds / max) * 100)}%` }} /></div>
    </div>
  );
}

function ResultsTable({ nodes, active, onSelect }: { nodes: NodeResult[]; active: boolean; onSelect?: (uid: string) => void }) {
  const sorted = useMemo(() => [...nodes].sort((a, b) => (a.started_at ?? 0) - (b.started_at ?? 0)), [nodes]);
  const max = Math.max(...sorted.map((n) => n.execution_time ?? 0), 0.001);
  const columns: Column<NodeResult>[] = [
    { key: "status", header: "Status", width: "120px", cell: (n) => <StatusBadge status={n.status} /> },
    { key: "name", header: "Resource", cell: (n) => onSelect ? <button type="button" title={n.resource_type} className="mono truncate text-left hover:text-[var(--link)] hover:underline" onClick={() => onSelect(n.unique_id)}>{n.name}</button> : <span className="mono" title={n.resource_type}>{n.name}</span> },
    { key: "time", header: "Duration", width: "130px", cell: (n) => <TimeBar seconds={n.execution_time} max={max} /> },
    { key: "rows", header: "Rows", width: "72px", align: "right", cell: (n) => n.rows_affected ?? (n.failures ? `${n.failures} failing` : "-") },
    { key: "msg", header: "Message", width: "20%", cell: (n) => <span className="text-[var(--muted)]" title={n.message ?? ""}>{n.message ?? ""}</span> },
  ];
  if (!nodes.length) {
    return <EmptyState compact title={active ? "Results appear when the command finishes" : "No per-resource results"}
      description={active ? "dbt reports every resource at the end of the invocation. Watch it live under Run events or Logs." : "This command did not report results for individual resources."} />;
  }
  return <Table columns={columns} rows={sorted} rowKey={(n) => n.unique_id} minWidth={660} />;
}

// ---------------------------------------------------------------- run events

const STATE_ICON: Record<NodeEvent["state"], { icon: React.ReactNode; label: string }> = {
  running: { icon: <Spinner size={14} />, label: "Running" },
  ok: { icon: <CircleCheck size={14} className="text-[var(--ok)]" />, label: "Succeeded" },
  pass: { icon: <CircleCheck size={14} className="text-[var(--ok)]" />, label: "Passed" },
  warn: { icon: <CircleAlert size={14} className="text-[var(--warn)]" />, label: "Warning" },
  error: { icon: <CircleAlert size={14} className="text-[var(--err)]" />, label: "Failed" },
  fail: { icon: <CircleAlert size={14} className="text-[var(--err)]" />, label: "Failed" },
  skip: { icon: <CircleSlash size={14} className="text-[var(--muted)]" />, label: "Skipped" },
};

type EventRow = { key: string; event: React.ReactNode; time: string; resource: React.ReactNode; action: string; duration: React.ReactNode; details: React.ReactNode };

function EventsTable({ run, lines, onSelect }: { run: DbtRun; lines: string[]; onSelect?: (name: string) => void }) {
  const events = useMemo(() => parseEvents(lines), [lines]);
  const phases = useMemo(() => new Map((run.nodes ?? []).map((n) => [n.name, phasesOf(n)])), [run.nodes]);
  const active = ACTIVE.includes(run.status);
  const max = Math.max(...events.map((e) => e.seconds ?? 0), 0.001);
  const muted = (text: string) => <span className="text-[var(--muted)]">{text}</span>;
  const rows: EventRow[] = [
    { key: "queued", event: <span className="inline-flex items-center gap-2"><CircleDashed size={14} className="text-[var(--muted)]" />Run queued</span>, time: fmtClock(run.created_at), resource: "", action: "", duration: "", details: muted(runLabel(run)) },
    ...(run.start_time ? [{ key: "started", event: <span className="inline-flex items-center gap-2"><Play size={14} className="text-[var(--accent-text)]" />Run started</span>, time: fmtClock(run.start_time), resource: "", action: "", duration: "", details: muted(run.origin === "job" ? "Started by a job" : "Started manually") }] : []),
    ...events.map((e) => {
      const s = STATE_ICON[e.state];
      const p = phases.get(e.name);
      return {
        key: e.key, time: e.clock, action: e.action,
        event: <span className="inline-flex items-center gap-2">{s.icon}{s.label}<span className="text-[var(--muted)]">{e.index}/{e.total}</span></span>,
        resource: onSelect ? <button type="button" className="mono text-left hover:text-[var(--link)] hover:underline" onClick={() => onSelect(e.name)}>{e.name}</button> : <span className="mono">{e.name}</span>,
        duration: e.state === "running" ? muted("In progress") : <TimeBar seconds={e.seconds} max={max} />,
        details: <span className="text-[var(--muted)]">{p?.length ? p.map((x, i) => <Fragment key={x.name}>{i > 0 && " · "}{x.name} {x.seconds.toFixed(2)}s</Fragment>) : e.detail}</span>,
      };
    }),
    ...(run.end_time ? [{
      key: "ended", time: fmtClock(run.end_time), resource: "", action: "", duration: "",
      event: <span className="inline-flex items-center gap-2"><Flag size={14} className={run.status === "success" ? "text-[var(--ok)]" : "text-[var(--err)]"} />Run {run.status === "success" ? "finished" : run.status === "cancelled" ? "canceled" : "failed"}</span>,
      details: muted(`${run.start_time ? fmtDuration(run.end_time - run.start_time) : ""}${run.returncode != null && run.returncode !== 0 ? `, exit code ${run.returncode}` : ""}`),
    }] : []),
  ];
  const columns: Column<EventRow>[] = [
    { key: "event", header: "Event", width: "180px", cell: (r) => r.event },
    { key: "time", header: "Time", width: "90px", cell: (r) => <span className="tabular-nums">{r.time}</span> },
    { key: "resource", header: "Resource", width: "26%", cell: (r) => r.resource },
    { key: "action", header: "Action", width: "14%", cell: (r) => <span title={r.action}>{r.action}</span> },
    { key: "duration", header: "Duration", width: "140px", cell: (r) => r.duration },
    { key: "details", header: "Details", cell: (r) => r.details },
  ];
  return (
    <>
      <Table columns={columns} rows={rows} rowKey={(r) => r.key} minWidth={900} />
      {!events.length && !active && run.status !== "pending" && <p className="px-3 py-4 text-[var(--muted)]">This command did not print per-resource progress. See Logs for the full output.</p>}
    </>
  );
}

function fmtClock(ms: number): string {
  return new Date(ms).toLocaleTimeString([], { hour12: false });
}

// ---------------------------------------------------------------- logs

function LogView({ lines, live }: { lines: string[]; live: boolean }) {
  const [q, setQ] = useState("");
  const [only, setOnly] = useState(false);
  const [cursor, setCursor] = useState(0);
  const box = useRef<HTMLDivElement>(null);
  const stick = useRef(true);
  const needle = q.trim().toLowerCase();
  const matches = useMemo(() => (needle ? lines.flatMap((l, i) => (l.toLowerCase().includes(needle) ? [i] : [])) : []), [lines, needle]);
  const at = matches.length ? Math.min(cursor, matches.length - 1) : 0;
  const shown = useMemo(() => lines.map((l, i) => ({ l, i })).filter((x) => !only || !needle || matches.includes(x.i)), [lines, only, needle, matches]);

  useEffect(() => {
    const el = box.current;
    if (el && stick.current && !needle) el.scrollTop = el.scrollHeight;
  }, [lines, needle]);
  useEffect(() => {
    if (matches.length) box.current?.querySelector(`[data-line="${matches[at]}"]`)?.scrollIntoView({ block: "center" });
  }, [at, matches]);

  const step = (d: number) => matches.length && setCursor((c) => (Math.min(c, matches.length - 1) + d + matches.length) % matches.length);
  function highlight(text: string) {
    if (!needle) return text || " ";
    const parts: React.ReactNode[] = [];
    const low = text.toLowerCase();
    let pos = 0;
    for (let i = low.indexOf(needle); i >= 0; i = low.indexOf(needle, pos)) {
      parts.push(text.slice(pos, i), <mark key={i} className="rounded-sm bg-[var(--warn)] px-0 text-[var(--bg)]">{text.slice(i, i + needle.length)}</mark>);
      pos = i + needle.length;
    }
    parts.push(text.slice(pos));
    return parts;
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex shrink-0 items-center gap-2 border-b border-[var(--divider)] px-3 py-1.5">
        <SearchInput value={q} onValueChange={(v) => { setQ(v); setCursor(0); }} placeholder="Search the log" aria-label="Search the log"
          onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); step(e.shiftKey ? -1 : 1); } }} />
        {needle && <span className="min-w-16 text-[var(--muted)]">{matches.length ? `${at + 1} of ${matches.length}` : "No matches"}</span>}
        <IconButton size="sm" label="Previous match" icon={<ChevronUp />} disabled={!matches.length} onClick={() => step(-1)} />
        <IconButton size="sm" label="Next match" icon={<ChevronDown />} disabled={!matches.length} onClick={() => step(1)} />
        <label className="flex items-center gap-1.5"><input type="checkbox" checked={only} onChange={(e) => setOnly(e.target.checked)} />Only matching lines</label>
        <div className="ml-auto flex items-center gap-1">
          <IconButton size="sm" label="Copy the log" icon={<Copy />} onClick={() => void copyText(lines.join("\n"), "Log")} />
          <IconButton size="sm" label="Download the log" icon={<Download />} onClick={() => {
            const a = document.createElement("a");
            a.href = URL.createObjectURL(new Blob([lines.join("\n")], { type: "text/plain" }));
            a.download = "dbt.log";
            a.click();
            URL.revokeObjectURL(a.href);
          }} />
        </div>
      </div>
      <div ref={box} onScroll={(e) => { const el = e.currentTarget; stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24; }} className="mono min-h-0 flex-1 overflow-auto py-1 text-[12px] leading-5">
        {shown.map(({ l, i }) => {
          const lvl = levelOf(l);
          return (
            <div key={i} data-line={i} className={cx("flex whitespace-pre-wrap px-3", lvl === "error" && "text-[var(--err)]", lvl === "warn" && "text-[var(--warn)]", lvl === "ok" && "text-[var(--ok)]", matches[at] === i && "bg-[var(--selected)]")}>
              <span className="mr-3 w-8 shrink-0 select-none text-right text-[var(--faint)]">{i + 1}</span>
              <span className="min-w-0 break-all">{highlight(l)}</span>
            </div>
          );
        })}
        {live && <div className="animate-pulse px-3 text-[var(--muted)]">...</div>}
        {!lines.length && !live && <div className="px-3 py-3 text-[var(--muted)]">This run has no log output.</div>}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- one run

/** Header strip, tabs and content for one run. Used by the bottom panel of the Project tab and by the Runs tab. Mount with key=run id. */
export function RunDetails({ initial, onChanged, onSelectResource, view, onView, compact }: {
  initial: DbtRun; onChanged: () => void; onSelectResource?: (uid: string) => void; view: RunView; onView: (v: RunView) => void; compact?: boolean;
}) {
  const readable = useHasPermission("code.execute");
  const { run, lines, progress } = useRunStream(initial, readable, onChanged);
  const active = ACTIVE.includes(run.status);
  const now = useClock(active);
  const duration = run.start_time ? (run.end_time ?? (now || run.start_time)) - run.start_time : null;
  const counts = Object.entries(run.summary.counts ?? {});
  const byName = useMemo(() => new Map((run.nodes ?? []).map((n) => [n.name, n.unique_id])), [run.nodes]);

  async function cancel() {
    try { await api(`/api/dbt/runs/${run.id}/cancel`, { method: "POST" }); toast.success("Cancelling dbt run"); } catch (e) { toast.error(e); }
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className={cx("flex shrink-0 flex-wrap items-center gap-x-4 gap-y-1 px-3", compact ? "py-1.5" : "border-b border-[var(--divider)] px-4 py-3")}>
        <StatusBadge status={run.status} />
        <span className="font-semibold">Run #{run.id}</span>
        <span className="mono text-[12px]">{runLabel(run)}{run.args.vars ? ` --vars '${run.args.vars}'` : ""}{run.args.threads ? ` --threads ${run.args.threads}` : ""}</span>
        <span className="text-[var(--muted)]">{fmtTime(run.start_time ?? run.created_at)}</span>
        <span className="text-[var(--muted)]">{fmtDuration(duration)}</span>
        {run.origin === "job" && <Badge>Started by a job</Badge>}
        {counts.map(([k, v]) => <span key={k} className="inline-flex items-center gap-1 text-[var(--muted)]"><StatusDot tone={statusOf(k).tone} />{v} {k}</span>)}
        {active && <Progress done={progress.done} total={progress.total} />}
        {active && readable && <Button size="sm" variant="danger" className="ml-auto" onClick={() => void cancel()}>Cancel run</Button>}
      </div>
      <Tabs<RunView> className="shrink-0 px-3" value={view} onChange={onView}
        tabs={[{ value: "results", label: "Results", count: run.nodes?.length || undefined }, { value: "events", label: "Run events" }, { value: "logs", label: "Logs", count: lines.length || undefined }]} />
      <div className="min-h-0 flex-1 overflow-auto">
        {!readable ? <EmptyState compact art="list" title="Run output is hidden from your role" description={`The results and log hold compiled SQL and row values. ${RUN_DENIED}`} /> : (
          <>
            {view === "results" && <ResultsTable nodes={run.nodes ?? []} active={active} onSelect={onSelectResource} />}
            {view === "events" && <EventsTable run={run} lines={lines} onSelect={onSelectResource ? (name) => { const uid = byName.get(name); if (uid) onSelectResource(uid); } : undefined} />}
            {view === "logs" && <LogView lines={lines} live={active} />}
          </>
        )}
      </div>
    </div>
  );
}
