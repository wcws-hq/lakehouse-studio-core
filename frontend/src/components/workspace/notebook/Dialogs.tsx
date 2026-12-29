// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { Command } from "cmdk";
import { useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import { ChevronDown, ChevronUp, Clock, Pencil, Search, Trash2, X } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, Chip, Dialog, EmptyState, Field, IconButton, IconTile, Input, Select, Skeleton, cx, toast } from "@/components/shell";
import { draftFromJob, toPayload, withDefaults } from "@/components/jobs/draft";
import type { Job } from "@/components/jobs/types";
import { GIT_ID, USERS_ID } from "@/components/editor/files/filesApi";
import type { OpenNode } from "../NodeChrome";
import type { NotebookContent, NotebookWidget, TreeFolder, WidgetType } from "../types";
import { ErrorBanner, errorMessage } from "../ui";
import { ShortcutRow } from "@/components/help/ShortcutsHost";
import { SHORTCUT_GROUPS } from "@/components/help/shortcuts";

// ---------------------------------------------------------------- schedule

type JobSummary = { id: number; name: string; schedule: { cron: string; timezone: string; paused: boolean } | null; next_run_at: number | null; tasks: { type: string; config: { notebook_id?: string } }[] };
const UNITS = [{ value: "minute", label: "Minute" }, { value: "hour", label: "Hour" }, { value: "day", label: "Day" }, { value: "week", label: "Week" }];

function intervalCron(n: number, unit: string): string {
  if (unit === "minute") return `*/${n} * * * *`;
  if (unit === "hour") return `0 */${n} * * *`;
  if (unit === "day") return `0 0 */${n} * *`;
  return "0 0 * * 0";
}

/** The interval picker's form of a cron expression it produced, or null for any other expression. */
function parseInterval(cron: string): { every: string; unit: string } | null {
  const c = cron.trim().split(/\s+/).join(" ");
  if (c === "0 0 * * 0") return { every: "1", unit: "week" };
  const patterns: [RegExp, string][] = [[/^\*\/(\d+) \* \* \* \*$/, "minute"], [/^0 \*\/(\d+) \* \* \*$/, "hour"], [/^0 0 \*\/(\d+) \* \*$/, "day"]];
  for (const [re, unit] of patterns) {
    const m = re.exec(c);
    if (m) return { every: m[1], unit };
  }
  return null;
}

export function ScheduleDialog({ node, widgets, onClose }: { node: OpenNode; widgets: NotebookWidget[]; onClose: () => void }) {
  const [jobs, setJobs] = useState<JobSummary[] | null>(null);
  const [view, setView] = useState<"list" | "form" | "delete">("list");
  const [target, setTarget] = useState<JobSummary | null>(null); // the job being edited or deleted; null in the form means a new schedule
  const [name, setName] = useState(node.name);
  const [mode, setMode] = useState<"interval" | "cron">("interval");
  const [every, setEvery] = useState("1");
  const [unit, setUnit] = useState("day");
  const [cron, setCron] = useState("0 9 * * *");
  const [tz, setTz] = useState(() => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC");
  const [paused, setPaused] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = () => api<JobSummary[]>("/api/jobs").then((all) => {
    setJobs(all.filter((j) => j.tasks.some((t) => t.type === "notebook" && t.config.notebook_id === node.id)));
  }).catch((e) => setError(errorMessage(e)));
  useEffect(() => {
    // initial list of this notebook's schedules
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const n = Number(every);
  const expr = mode === "interval" ? intervalCron(n, unit) : cron.trim();
  const valid = name.trim() && (mode === "cron" ? expr : Number.isInteger(n) && n >= 1 && n <= (unit === "minute" ? 59 : unit === "hour" ? 23 : unit === "day" ? 31 : 1));

  const openNew = () => {
    setTarget(null); setName(node.name); setMode("interval"); setEvery("1"); setUnit("day"); setCron("0 9 * * *"); setPaused(false);
    setError(null); setView("form");
  };
  const openEdit = (j: JobSummary) => {
    setTarget(j); setName(j.name); setError(null);
    const parsed = j.schedule ? parseInterval(j.schedule.cron) : null;
    setMode(parsed || !j.schedule ? "interval" : "cron");
    setEvery(parsed?.every ?? "1"); setUnit(parsed?.unit ?? "day"); setCron(j.schedule?.cron ?? "0 9 * * *");
    if (j.schedule) setTz(j.schedule.timezone);
    setPaused(j.schedule?.paused ?? false);
    setView("form");
  };
  const openDelete = (j: JobSummary) => { setTarget(j); setError(null); setView("delete"); };
  const backToList = () => { setView("list"); setError(null); };

  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      const schedule = { cron: expr, timezone: tz, paused };
      if (target) {
        // Only the name and the schedule change; every other setting of the job is written back as it is.
        const job = withDefaults(await api<Job>(`/api/jobs/${target.id}`));
        await api(`/api/jobs/${target.id}`, { method: "PUT", body: JSON.stringify(toPayload({ ...draftFromJob(job), name: name.trim(), schedule })), quiet: true });
      } else {
        const params = Object.fromEntries(widgets.map((w) => [w.name, w.value]));
        await api("/api/jobs", { method: "POST", body: JSON.stringify({
          name: name.trim(), tasks: [{ task_key: "notebook", type: "notebook", config: { notebook_id: node.id, parameters: params } }], schedule,
        }), quiet: true });
      }
      toast.success(target ? "Schedule updated" : "Schedule created");
      setView("list");
      await load();
    } catch (e) { setError(errorMessage(e)); } finally { setBusy(false); }
  };
  const remove = async () => {
    if (!target) return;
    setBusy(true);
    setError(null);
    try {
      await api(`/api/jobs/${target.id}`, { method: "DELETE", quiet: true });
      toast.success("Schedule deleted");
      setView("list");
      await load();
    } catch (e) { setError(errorMessage(e)); } finally { setBusy(false); }
  };

  const footer = view === "form" ? <><Button onClick={backToList}>Cancel</Button><Button variant="primary" disabled={!valid || busy} loading={busy} onClick={save}>{target ? "Save" : "Create"}</Button></>
    : view === "delete" ? <><Button onClick={backToList} disabled={busy}>Cancel</Button><Button variant="danger" disabled={busy} loading={busy} onClick={remove}>Delete job</Button></>
    : <><Button onClick={onClose}>Close</Button><Button variant="primary" onClick={openNew}>Add schedule</Button></>;

  return (
    <Dialog title={view === "form" ? (target ? "Edit schedule" : "New schedule") : view === "delete" ? "Delete job?" : "Schedules"} onClose={onClose} width={560} footer={footer}>
      {error && <div className="mb-3"><ErrorBanner message={error} /></div>}
      {view === "list" && (
        jobs === null ? <div className="flex flex-col gap-2">{[0, 1].map((i) => <Skeleton key={i} className="h-14 rounded-lg" />)}</div>
          : jobs.length === 0 ? <EmptyState compact art="list" title="No schedules yet" description={`Add a schedule to run "${node.name}" on a regular basis.`} />
          : jobs.map((j) => (
            <div key={j.id} className="mb-2 flex items-center justify-between gap-3 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-3 py-2.5">
              <div className="flex min-w-0 items-center gap-3">
                <IconTile icon={<Clock />} hue="amber" size="sm" />
                <div className="min-w-0"><Link href={`/jobs/${j.id}`} className="block truncate text-[var(--link)] hover:underline">{j.name}</Link>
                  <div className="mono text-[12px] text-[var(--muted)]">{j.schedule ? `${j.schedule.cron} (${j.schedule.timezone})${j.schedule.paused ? ", paused" : ""}` : "No schedule"}</div></div>
              </div>
              <div className="flex shrink-0 items-center gap-1">
                {j.schedule?.paused ? <Badge tone="warn">Paused</Badge> : j.next_run_at ? <span className="mr-2 text-[12px] text-[var(--muted)]">{`Next run ${new Date(j.next_run_at).toLocaleString()}`}</span> : null}
                <IconButton label={`Edit schedule ${j.name}`} icon={<Pencil />} size="sm" onClick={() => openEdit(j)} />
                <IconButton label={`Delete job ${j.name}`} icon={<Trash2 />} size="sm" onClick={() => openDelete(j)} />
              </div>
            </div>
          ))
      )}
      {view === "delete" && target && (
        <p className="text-[var(--muted)]">This permanently deletes the job <b className="text-[var(--text)]">{target.name}</b> and its run history. The notebook itself is not changed.</p>
      )}
      {view === "form" && (
        <div className="flex flex-col gap-4">
          <Field label="Job name" required><Input value={name} onChange={(e) => setName(e.target.value)} wrapperClassName="w-full" /></Field>
          <div className="flex gap-2" role="group" aria-label="Schedule type">
            {(["interval", "cron"] as const).map((m) => <Chip key={m} selected={mode === m} onClick={() => setMode(m)}>{m === "interval" ? "Interval" : "Cron"}</Chip>)}
          </div>
          {mode === "interval" ? (
            <div><div className="mb-1 font-medium">Every</div>
              <div className="flex gap-2"><Input value={every} onChange={(e) => setEvery(e.target.value)} inputMode="numeric" aria-label="Interval" wrapperClassName="w-24" />
                <Select value={unit} onChange={setUnit} options={UNITS} className="w-40" aria-label="Interval unit" /></div>
              {unit === "week" && <p className="mt-1 text-[12px] text-[var(--muted)]">Weekly schedules run on Sunday at 00:00.</p>}
            </div>
          ) : (
            <Field label="Cron expression"><Input value={cron} onChange={(e) => setCron(e.target.value)} className="mono" wrapperClassName="w-full" /></Field>
          )}
          <Field label="Timezone"><Input value={tz} onChange={(e) => setTz(e.target.value)} wrapperClassName="w-full" /></Field>
          <label className="flex cursor-pointer items-center gap-2"><input type="checkbox" checked={paused} onChange={(e) => setPaused(e.target.checked)} className="size-4 accent-[var(--accent)]" />Paused</label>
          <div className="rounded-lg bg-[var(--surface-1)] px-3 py-2 text-[12px] text-[var(--muted)] shadow-[inset_0_0_0_1px_var(--line)]">
            Runs on the Python kernel and the workspace warehouse as <span className="mono text-[var(--text)]">{expr}</span>.{" "}
            {target ? "Parameter values stay as saved on the job." : `Parameter values ${widgets.length > 0 ? "are taken from the notebook's current parameters" : "are not used: this notebook has none"}.`}
          </div>
        </div>
      )}
    </Dialog>
  );
}

// ---------------------------------------------------------------- shortcuts

const NOTEBOOK_SHORTCUTS = SHORTCUT_GROUPS.find((g) => g.id === "notebook");

/** The notebook part of the shared shortcut list (components/help/shortcuts.ts). */
export function ShortcutsDialog({ onClose }: { onClose: () => void }) {
  return (
    <Dialog title="Keyboard shortcuts" onClose={onClose} width={640} description={NOTEBOOK_SHORTCUTS?.note} footer={<Button onClick={onClose}>Close</Button>}>
      {NOTEBOOK_SHORTCUTS?.shortcuts.map((s) => <ShortcutRow key={`${s.label}:${s.keys.join()}`} s={s} />)}
    </Dialog>
  );
}

// ---------------------------------------------------------------- parameters

export function WidgetDialog({ initial, existing, onSave, onClose }: { initial: NotebookWidget | null; existing: string[]; onSave: (w: NotebookWidget) => void; onClose: () => void }) {
  const [name, setName] = useState(initial?.name ?? "");
  const [type, setType] = useState<WidgetType>(initial?.type ?? "text");
  const [def, setDef] = useState(initial?.default ?? "");
  const [choices, setChoices] = useState((initial?.choices ?? []).join(", "));
  const [label, setLabel] = useState(initial?.label ?? "");
  const list = choices.split(",").map((c) => c.trim()).filter(Boolean);
  const needsChoices = type !== "text";
  const problem = !/^[A-Za-z_]\w*$/.test(name) ? "Use letters, digits and underscores; the name cannot start with a digit"
    : !initial && existing.includes(name) ? "A parameter with this name already exists"
    : needsChoices && list.length === 0 ? "Enter at least one choice"
    : (type === "dropdown" || type === "multiselect") && !list.includes(def) ? "The default value must be one of the choices" : null;
  // Keep the current value when it is still valid for the edited parameter; otherwise fall back to the default.
  const kept = initial?.value ?? "";
  const keepValue = kept !== "" && (type === "text" || type === "combobox" || kept.split(",").every((v) => list.includes(v)));
  return (
    <Dialog title={initial ? `Edit parameter ${initial.name}` : "Add parameter"} onClose={onClose} width={480}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" disabled={problem !== null} onClick={() => onSave({ name, type, default: def, choices: needsChoices ? list : null, label: label || null, value: keepValue ? kept : def })}>{initial ? "Save" : "Add"}</Button></>}>
      <div className="flex flex-col gap-3">
        <Field label="Parameter name"><Input value={name} onChange={(e) => setName(e.target.value)} disabled={!!initial} wrapperClassName="w-full" /></Field>
        <Field label="Type">
          <Select<WidgetType> value={type} onChange={setType} className="w-full" aria-label="Type" options={[{ value: "text", label: "Text" }, { value: "dropdown", label: "Dropdown" }, { value: "combobox", label: "Combobox" }, { value: "multiselect", label: "Multiselect" }]} /></Field>
        {needsChoices && <Field label="Choices (comma separated)"><Input value={choices} onChange={(e) => setChoices(e.target.value)} wrapperClassName="w-full" /></Field>}
        <Field label="Default value"><Input value={def} onChange={(e) => setDef(e.target.value)} wrapperClassName="w-full" /></Field>
        <Field label="Label (optional)"><Input value={label} onChange={(e) => setLabel(e.target.value)} wrapperClassName="w-full" /></Field>
        {problem && name !== "" && <div className="text-[var(--err)]">{problem}</div>}
        <p className="text-[var(--muted)]">SQL cells read the value as <span className="mono text-[var(--text)]">:{name || "name"}</span>. Python cells use <span className="mono text-[var(--text)]">dbutils.widgets.get(&quot;{name || "name"}&quot;)</span>.</p>
      </div>
    </Dialog>
  );
}

// ---------------------------------------------------------------- move

export function MoveDialog({ node, onClose, onMoved }: { node: OpenNode; onClose: () => void; onMoved: (n: OpenNode) => void }) {
  const [tree, setTree] = useState<TreeFolder[] | null>(null);
  const [target, setTarget] = useState(node.parent_id ?? "home");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => { api<{ folders: TreeFolder[] }>("/api/workspace/tree").then((t) => setTree(t.folders)).catch((e) => setError(errorMessage(e))); }, []);
  const options = useMemo(() => {
    const byId = new Map((tree ?? []).map((f) => [f.id, f]));
    return (tree ?? []).filter((f) => f.id !== USERS_ID && f.id !== GIT_ID).map((f) => {
      const parts: string[] = [];
      for (let cur: TreeFolder | undefined = f; cur; cur = cur.parent_id ? byId.get(cur.parent_id) : undefined) parts.unshift(cur.name);
      return { id: f.id, path: `/${parts.join("/")}` };
    }).sort((a, b) => a.path.localeCompare(b.path));
  }, [tree]);
  return (
    <Dialog title={`Move ${node.name}`} onClose={onClose} width={480} footer={<><Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" disabled={busy || target === node.parent_id} loading={busy} onClick={async () => {
        setBusy(true);
        try { onMoved({ ...node, ...(await api<OpenNode>(`/api/workspace/nodes/${node.id}`, { method: "PATCH", body: JSON.stringify({ parent_id: target }), quiet: true })), breadcrumb: node.breadcrumb }); toast.success("Notebook moved"); onClose(); }
        catch (e) { setError(errorMessage(e)); setBusy(false); }
      }}>Move</Button></>}>
      {error && <div className="mb-2"><ErrorBanner message={error} /></div>}
      {!tree && !error && <div className="flex flex-col gap-2">{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-7" />)}</div>}
      <div className="max-h-[280px] overflow-auto rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-1">
        {options.map((o) => (
          <label key={o.id} className={cx("flex cursor-pointer items-center gap-2 rounded-md px-3 py-1.5 hover:bg-[var(--hover)]", target === o.id && "bg-[var(--selected)]")}>
            <input type="radio" name="dest" checked={target === o.id} onChange={() => setTarget(o.id)} className="accent-[var(--accent)]" /><span className="truncate">{o.path}</span>
            {o.id === node.parent_id && <span className="ml-auto text-[12px] text-[var(--muted)]">current</span>}
          </label>
        ))}
      </div>
    </Dialog>
  );
}

export function RenameDialog({ name, onSubmit, onClose }: { name: string; onSubmit: (name: string) => Promise<void>; onClose: () => void }) {
  const [value, setValue] = useState(name);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const go = async () => { setBusy(true); try { await onSubmit(value.trim()); onClose(); } catch (e) { setError(errorMessage(e)); setBusy(false); } };
  return (
    <Dialog title="Rename" onClose={onClose} width={440} footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!value.trim() || value === name || busy} loading={busy} onClick={go}>Rename</Button></>}>
      <Input autoFocus value={value} onChange={(e) => setValue(e.target.value)} onFocus={(e) => e.target.select()} onKeyDown={(e) => e.key === "Enter" && value.trim() && !busy && go()} aria-label="Notebook name" wrapperClassName="w-full" />
      {error && <div className="mt-2"><ErrorBanner message={error} /></div>}
    </Dialog>
  );
}

// ---------------------------------------------------------------- command palette

export type PaletteAction = { id: string; label: string; shortcut?: string; run: () => void; disabled?: boolean };

export function CommandPalette({ actions, onClose }: { actions: PaletteAction[]; onClose: () => void }) {
  useEffect(() => {
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") { e.stopPropagation(); onClose(); } };
    document.addEventListener("keydown", key, true);
    return () => document.removeEventListener("keydown", key, true);
  }, [onClose]);
  return createPortal(
    <div className="ls-fade fixed inset-0 z-[70] flex items-start justify-center bg-[var(--overlay)] pt-[14vh] backdrop-blur-[6px]" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <Command label="Search actions" className="ls-pop w-[560px] max-w-[calc(100%-32px)] overflow-hidden rounded-xl border border-[var(--line-strong)] bg-[var(--panel)] shadow-[var(--shadow-menu)]">
        <div className="flex items-center gap-2 border-b border-[var(--divider)] px-4">
          <Search size={16} className="shrink-0 text-[var(--muted)]" />
          <Command.Input autoFocus placeholder="Search actions" className="h-12 w-full bg-transparent outline-none placeholder:text-[var(--faint)]" />
        </div>
        <Command.List className="max-h-[360px] overflow-auto p-1">
          <Command.Empty className="px-4 py-6 text-center text-[var(--muted)]">No matching actions</Command.Empty>
          {actions.map((a) => (
            <Command.Item key={a.id} value={a.label} disabled={a.disabled} onSelect={() => { onClose(); a.run(); }}
              className="flex h-9 cursor-pointer items-center justify-between rounded-md px-3 aria-disabled:opacity-45 data-[selected=true]:bg-[var(--selected)]">
              <span>{a.label}</span>{a.shortcut && <kbd className="rounded bg-[var(--surface-4)] px-1.5 py-0.5 text-[11px] text-[var(--muted)]">{a.shortcut}</kbd>}
            </Command.Item>
          ))}
        </Command.List>
      </Command>
    </div>, document.body);
}

// ---------------------------------------------------------------- find and replace

export function FindBar({ content, replaceMode, onClose, onGo, onReplaceAll }: {
  content: NotebookContent; replaceMode: boolean; onClose: () => void;
  onGo: (cellId: string, start: number, length: number) => void; onReplaceAll: (find: string, replace: string, caseSensitive: boolean) => number;
}) {
  const [find, setFind] = useState("");
  const [replace, setReplace] = useState("");
  const [caseSensitive, setCaseSensitive] = useState(false);
  const [cursor, setCursor] = useState(0);
  const [done, setDone] = useState<string | null>(null);
  const hits = useMemo(() => {
    if (!find) return [];
    const out: { cell: string; start: number }[] = [];
    for (const c of content.cells) {
      const hay = caseSensitive ? c.source : c.source.toLowerCase();
      const needle = caseSensitive ? find : find.toLowerCase();
      for (let i = hay.indexOf(needle); i >= 0; i = hay.indexOf(needle, i + needle.length)) out.push({ cell: c.id, start: i });
    }
    return out;
  }, [content, find, caseSensitive]);
  const current = hits.length ? Math.min(cursor, hits.length - 1) : 0;
  const step = (dir: 1 | -1) => {
    if (hits.length === 0) return;
    const next = (current + dir + hits.length) % hits.length;
    setCursor(next);
    onGo(hits[next].cell, hits[next].start, find.length);
  };
  const cellsWith = new Set(hits.map((h) => h.cell)).size;
  return (
    <div className="sticky top-0 z-10 mb-3 flex flex-wrap items-center gap-2 rounded-lg border border-[var(--line-strong)] bg-[var(--panel)] px-3 py-2 shadow-[var(--shadow-menu)]" role="search">
      <Input autoFocus value={find} onChange={(e) => { setFind(e.target.value); setCursor(0); setDone(null); }} placeholder="Find" aria-label="Find"
        onKeyDown={(e) => { if (e.key === "Enter") step(e.shiftKey ? -1 : 1); if (e.key === "Escape") onClose(); }} wrapperClassName="w-64" />
      {replaceMode && <Input value={replace} onChange={(e) => setReplace(e.target.value)} placeholder="Replace with" aria-label="Replace with" wrapperClassName="w-64" onKeyDown={(e) => e.key === "Escape" && onClose()} />}
      <label className="flex items-center gap-1.5 text-[12px]"><input type="checkbox" checked={caseSensitive} onChange={(e) => setCaseSensitive(e.target.checked)} className="accent-[var(--accent)]" />Match case</label>
      <span className="text-[12px] text-[var(--muted)]">{done ?? (find ? (hits.length ? `${current + 1} of ${hits.length} in ${cellsWith} cell${cellsWith === 1 ? "" : "s"}` : "No results") : "")}</span>
      <IconButton label="Previous match" icon={<ChevronUp />} size="sm" disabled={!hits.length} onClick={() => step(-1)} />
      <IconButton label="Next match" icon={<ChevronDown />} size="sm" disabled={!hits.length} onClick={() => step(1)} />
      {replaceMode && <Button size="sm" disabled={!hits.length} onClick={() => { const n = onReplaceAll(find, replace, caseSensitive); setDone(`Replaced ${n}`); }}>Replace all</Button>}
      <IconButton label="Close find" icon={<X />} size="sm" className="ml-auto" onClick={onClose} />
    </div>
  );
}
