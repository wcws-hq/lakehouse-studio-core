// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { Button, StatusDot, toast } from "@/components/shell";
import { ConfirmDialog } from "./extra";
import { useFetch } from "./ui";
import { NEW_KEY, TaskCanvas, type CanvasTask } from "./TaskCanvas";
import { TaskPanel, type TaskRefs } from "./TaskPanel";
import { blankTask, claimedKeys, nestedAsTask, normalizeTask, taskAsNested, taskProblem, uniqueKey, without, type Draft } from "./draft";
import type { Job, Meta, Position, Task, TaskType } from "./types";

type NotebookList = { items: { id: string; name: string; path: string }[] };
type DashboardList = { dashboards: { id: string; name: string }[] };
type SuiteList = { suites: { id: string; name: string; table_fqn: string }[] };
type DocIntelProjectList = { items: { id: string; name: string }[] };

/** JSON text with object keys sorted, so a client-built task and the server's copy of it compare equal despite key order. */
function stable(v: unknown): string {
  return JSON.stringify(v, (_k, val) => (val && typeof val === "object" && !Array.isArray(val) ? Object.fromEntries(Object.entries(val).sort(([a], [b]) => a.localeCompare(b))) : val));
}

/** Everything a task can point at: other jobs, workspace notebooks and dashboards. */
function useTaskRefs(jobId: number): TaskRefs {
  const jobs = useFetch<Job[]>("/api/jobs");
  const notebooks = useFetch<NotebookList>("/api/workspace/nodes?view=folder&parent=root&recursive=true&kind=notebook");
  const dashboards = useFetch<DashboardList>("/api/dashboards");
  const suites = useFetch<SuiteList>("/api/quality/suites");
  const projects = useFetch<DocIntelProjectList>("/api/docintel/projects");
  return useMemo(() => ({
    jobs: (jobs.data ?? []).filter((j) => j.id !== jobId).map((j) => ({ id: j.id, name: j.name, parameters: j.parameters ?? [] })),
    notebooks: notebooks.data?.items ?? [],
    dashboards: dashboards.data?.dashboards ?? [],
    suites: suites.data?.suites ?? [],
    projects: projects.data?.items ?? [],
  }), [jobs.data, notebooks.data, dashboards.data, suites.data, projects.data, jobId]);
}

/** What a for each node says about its inputs: the entry count of a JSON array, a reference as typed. */
function inputsSummary(inputs: string): string {
  const s = inputs.trim();
  if (!s) return "Unspecified inputs";
  try {
    const v: unknown = JSON.parse(s);
    if (Array.isArray(v)) return `${v.length} input${v.length === 1 ? "" : "s"}`;
  } catch { /* a reference or a half typed value: shown as typed */ }
  return s;
}

/** One line under the task title on the canvas. */
function subtitle(t: Task, refs: TaskRefs): string {
  const firstLine = (s: string) => s.split("\n").find((l) => l.trim())?.trim() ?? "";
  switch (t.type) {
    case "sql": return t.config.source ? `git: ${t.config.source.path || "Unspecified file"}` : firstLine(t.config.statement) || "Unspecified query";
    case "dbt": return `dbt ${t.config.command}${t.config.select ? ` ${t.config.select}` : ""}${t.config.source ? ` (git: ${t.config.source.branch})` : ""}`;
    case "shell": return firstLine(t.config.command) || "Unspecified command";
    case "python": return firstLine(t.config.code) || "Unspecified script";
    case "notebook": return t.config.source ? `git: ${t.config.source.path || "Unspecified file"}` : refs.notebooks.find((n) => n.id === t.config.notebook_id)?.name ?? "Unspecified notebook";
    case "run_job": return refs.jobs.find((j) => j.id === t.config.job_id)?.name ?? "Unspecified job";
    case "if_else": return t.config.left ? `${t.config.left} ${t.config.op} ${t.config.right}` : "Unspecified condition";
    case "dashboard": return refs.dashboards.find((d) => d.id === t.config.dashboard_id)?.name ?? "Unspecified dashboard";
    case "quality": return refs.suites.find((s) => s.id === t.config.suite_id)?.name ?? "Unspecified suite";
    case "docintel": return t.config.project_id ? `${refs.projects.find((p) => p.id === t.config.project_id)?.name ?? "Unknown project"}: ${t.config.path || "no folder"}` : "Unspecified project";
    case "for_each": return `${inputsSummary(t.config.inputs)}, ${t.config.concurrency} at a time`;
  }
}

/** Replaces every reference to `from` with `to` (a rename) in the dependencies of `tasks`. */
function renameRefs(tasks: Task[], from: string, to: string): Task[] {
  if (from === to) return tasks;
  return tasks.map((t) => ({
    ...t,
    depends_on: t.depends_on.map((d) => (d === from ? to : d)),
    outcomes: Object.fromEntries(Object.entries(t.outcomes).map(([k, v]) => [k === from ? to : k, v])),
  }));
}

/** Task graph with a configuration panel for the selected task. Every change is saved to the job right away. */
export function JobEditor({ job, meta, onSave }: {
  job: Job; meta: Meta;
  /** Saves part of the job. Rejects with the server's message; `optimistic` shows the change before the server confirms it. */
  onSave: (patch: Partial<Draft>, optimistic?: boolean) => Promise<void>;
}) {
  const refs = useTaskRefs(job.id);
  const pipeline = job.kind === "pipeline";
  const readOnly = !job.can_manage; // the server withholds task settings from people who cannot manage the job, so there is nothing to edit
  const [selected, setSelected] = useState<string | null>(pipeline && job.tasks.length === 1 ? job.tasks[0].task_key : null);
  const [edit, setEdit] = useState<Task | null>(() => (pipeline && job.tasks.length === 1 ? job.tasks[0] : null));
  /** The task inside the selected for each node is being edited rather than the node itself. */
  const [inner, setInner] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [toDelete, setToDelete] = useState<string | null>(null);

  const isNew = selected === NEW_KEY;
  const savedSel = isNew ? undefined : job.tasks.find((t) => t.task_key === selected);
  // Dependencies are saved the moment they change; the form always shows the saved ones.
  const current: Task | null = edit && savedSel ? { ...edit, depends_on: savedSel.depends_on, outcomes: savedSel.outcomes, position: savedSel.position } : (edit ?? savedSel ?? null);
  const dirty = isNew || (!!current && !!savedSel && stable({ ...normalizeTask(current), position: undefined }) !== stable({ ...normalizeTask(savedSel), position: undefined }));

  const loop = current?.type === "for_each" ? current : null;
  const innerOn = inner && loop !== null;
  /** Keys the task being edited may not take: every other task of the job and the tasks inside for each loops. */
  const otherKeys = job.tasks.filter((t) => t !== savedSel).flatMap(claimedKeys);

  const loopOf = (t: Task): CanvasTask["forEach"] => {
    if (t.type !== "for_each") return undefined;
    const n = t.config?.task;
    return { inner: readOnly || !n ? null : { type: n.type, title: n.task_key, subtitle: subtitle(nestedAsTask(n), refs) } };
  };
  const canvasTasks: CanvasTask[] = [
    ...job.tasks.map((t) => {
      const shown = current && savedSel === t ? current : t;
      return { key: t.task_key, type: shown.type, title: shown.task_key, subtitle: readOnly ? "Settings hidden" : subtitle(shown, refs), depends_on: t.depends_on, outcomes: t.outcomes, position: t.position, forEach: loopOf(shown) };
    }),
    ...(isNew && current ? [{ key: NEW_KEY, type: current.type, title: current.task_key, subtitle: subtitle(current, refs), depends_on: current.depends_on, outcomes: current.outcomes, draft: true, forEach: loopOf(current) }] : []),
  ];

  const select = (key: string | null, innerClick = false) => {
    setError(null);
    if (key === selected) { setInner(innerClick); return; }
    if (key === NEW_KEY) return;
    setSelected(key);
    setInner(innerClick);
    setEdit(key ? (job.tasks.find((t) => t.task_key === key) ?? null) : null);
  };

  async function commit(tasks: Task[], optimistic = false) {
    setError(null);
    try {
      await onSave({ tasks }, optimistic);
    } catch (e) {
      toast.error(e);
      throw e;
    }
  }

  function addTask(type: TaskType) {
    setError(null);
    const task = blankTask(type);
    if (savedSel) {
      task.depends_on = [savedSel.task_key];
      if (savedSel.type === "if_else") task.outcomes = { [savedSel.task_key]: "true" };
    }
    if (task.type === "for_each") task.config.task.task_key = uniqueKey("process", job.tasks.flatMap(claimedKeys));
    setSelected(NEW_KEY);
    setInner(false);
    setEdit(task);
  }

  async function save() {
    if (!current) return;
    const problem = taskProblem(current, job.tasks.filter((t) => t.task_key !== savedSel?.task_key), isNew);
    if (problem) { setError(problem); return; }
    setBusy(true);
    try {
      const base = isNew ? [...job.tasks, current] : renameRefs(job.tasks.map((t) => (t === savedSel ? current : t)), savedSel?.task_key ?? "", current.task_key);
      await commit(base);
      toast.success(isNew ? "Task created" : "Task saved");
      setSelected(current.task_key);
      setEdit(null); // the panel then shows the task as the server stored it (it may normalize options), so nothing is left "unsaved"
    } catch { /* commit already showed the error toast */ }
    setBusy(false);
  }

  function cancel() {
    setError(null);
    if (isNew) { setSelected(null); setInner(false); setEdit(null); } else setEdit(savedSel ?? null);
  }

  async function removeTask(key: string) {
    const tasks = job.tasks.filter((t) => t.task_key !== key).map((t) => ({
      ...t, depends_on: t.depends_on.filter((d) => d !== key), outcomes: without(t.outcomes, key),
    }));
    await commit(tasks);
    toast.success("Task deleted");
    if (selected === key) { setSelected(null); setInner(false); setEdit(null); }
  }

  function connect(source: string, target: string, outcome: "true" | "false" | null) {
    if (source === NEW_KEY) { toast.warning("Create the task before connecting it to other tasks."); return; }
    const sourceTask = job.tasks.find((t) => t.task_key === source);
    const branch = sourceTask?.type === "if_else" ? (outcome ?? "true") : null;
    if (target === NEW_KEY) {
      setEdit((t) => (t && !t.depends_on.includes(source) ? { ...t, depends_on: [...t.depends_on, source], outcomes: branch ? { ...t.outcomes, [source]: branch } : t.outcomes } : t));
      return;
    }
    void commit(job.tasks.map((t) => (t.task_key === target
      ? { ...t, depends_on: [...t.depends_on, source], outcomes: branch ? { ...t.outcomes, [source]: branch } : t.outcomes } : t))).catch(() => undefined);
  }

  function disconnect(source: string, target: string) {
    if (target === NEW_KEY) { setEdit((t) => (t ? { ...t, depends_on: t.depends_on.filter((d) => d !== source) } : t)); return; }
    void commit(job.tasks.map((t) => (t.task_key === target
      ? { ...t, depends_on: t.depends_on.filter((d) => d !== source), outcomes: without(t.outcomes, source) } : t))).catch(() => undefined);
  }

  function setPositions(positions: Record<string, Position>, optimistic: boolean) {
    void commit(job.tasks.map((t) => (positions[t.task_key] ? { ...t, position: positions[t.task_key] } : t)), optimistic).catch(() => undefined);
  }

  async function clone(key: string) {
    const src = job.tasks.find((t) => t.task_key === key);
    if (!src) return;
    let name = `${key}_copy`;
    for (let n = 2; job.tasks.some((t) => t.task_key === name); n++) name = `${key}_copy_${n}`;
    const copy: Task = { ...structuredClone(src), task_key: name, position: src.position ? { x: src.position.x + 40, y: src.position.y + 110 } : undefined };
    if (copy.type === "for_each") copy.config.task.task_key = uniqueKey(`${copy.config.task.task_key}_copy`, [...job.tasks.flatMap(claimedKeys), name]);
    try { await commit([...job.tasks, copy]); toast.success("Task cloned"); setSelected(name); setInner(false); setEdit(copy); } catch { /* commit already showed the error toast */ }
  }

  return (
    <div className="flex h-full min-h-0 flex-col gap-3">
      <div className="min-h-[240px] flex-1 overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--bg)]">
        <TaskCanvas tasks={canvasTasks} selected={selected} selectedInner={innerOn} onSelect={select} readOnly={readOnly}
          onAddTask={pipeline || readOnly ? undefined : addTask}
          onMove={(p) => setPositions(p, true)} onAutoLayout={(p) => setPositions(p, false)}
          onConnect={connect} onDisconnect={disconnect} onCloneTask={pipeline ? undefined : clone}
          onDeleteTask={(key) => (key === NEW_KEY ? cancel() : pipeline ? toast.warning("A pipeline always has its dbt task.") : setToDelete(key))} />
      </div>
      {current && !readOnly && (
        <section className="flex max-h-[58%] min-h-[220px] flex-col overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--panel)]">
          <div className="min-h-0 flex-1 overflow-auto">
            {loop && innerOn ? (
              <TaskPanel key={`${selected}:loop`} task={nestedAsTask(loop.config.task)} tasks={[]} originalKey={`${savedSel?.task_key ?? "new"}/loop`} usedKeys={[...otherKeys, loop.task_key]} meta={meta} refs={refs}
                onChange={(t) => { setError(null); setEdit({ ...loop, config: { ...loop.config, task: taskAsNested(t) } }); }} />
            ) : (
              <TaskPanel key={`${selected}:node`} task={current} tasks={job.tasks} originalKey={savedSel?.task_key ?? null} usedKeys={loop ? [...otherKeys, loop.config.task.task_key] : otherKeys} meta={meta} refs={refs}
                onChange={(t) => { setError(null); setEdit(t); }}
                onDepends={(depends_on, outcomes) => {
                  setError(null);
                  if (isNew) setEdit({ ...current, depends_on, outcomes });
                  else void commit(job.tasks.map((t) => (t === savedSel ? { ...t, depends_on, outcomes } : t))).catch(() => undefined);
                }} />
            )}
          </div>
          <footer className="flex items-center gap-3 border-t border-[var(--divider)] bg-[var(--surface-1)] px-6 py-3 max-sm:px-3">
            {error ? <span className="min-w-0 flex-1 truncate text-[var(--err)]" title={error}>{error}</span>
              : <span className="flex flex-1 items-center gap-2 text-[var(--muted)]">{dirty && !isNew ? <><StatusDot tone="warn" />Unsaved changes</> : null}</span>}
            <Button onClick={cancel} disabled={busy}>Cancel</Button>
            <Button variant="primary" onClick={save} loading={busy} disabled={!dirty}>{isNew ? "Create task" : "Save task"}</Button>
          </footer>
        </section>
      )}
      {toDelete && (
        <ConfirmDialog title="Delete task?" confirmLabel="Delete"
          message={<>This removes <b className="text-[var(--text)]">{toDelete}</b> from the job. Tasks that depend on it lose that dependency.</>}
          onCancel={() => setToDelete(null)} onConfirm={async () => { await removeTask(toDelete); setToDelete(null); }} />
      )}
    </div>
  );
}
