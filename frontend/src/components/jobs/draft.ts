// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { retryErrors } from "@/components/retry/RetryPolicyEditor";
import { toPolicy } from "./retryAdapter";
import type { GitSource, Job, Library, JobIn, JobParameter, Kind, NestedTask, Notifications, RunOn, Task, TaskType } from "./types";

export type Draft = {
  name: string;
  description: string;
  kind: Kind;
  tasks: Task[];
  tags: { key: string; value: string }[];
  schedule: Job["schedule"];
  continuous: Job["continuous"];
  file_arrival: Job["file_arrival"];
  parameters: JobParameter[];
  notifications: Notifications;
  max_concurrent: number;
  default_retry: Job["default_retry"];
  timeout_seconds: number;
};

const TASK_KEY_PATTERN = /^[A-Za-z0-9_.-]{1,100}$/;
export const PARAM_NAME_PATTERN = /^[A-Za-z0-9_-]{1,100}$/;
const NO_NOTIFICATIONS: Notifications = { destinations: [], mute_skipped: false, mute_canceled: false };

/** The task a for each loop repeats, as a standalone task so the task form and the validation can handle it like any other. It has no upstream tasks. */
export function nestedAsTask(n: NestedTask): Task {
  return { ...n, depends_on: [], run_if: "all_success", outcomes: {} };
}

/** Inverse of `nestedAsTask`. Never called with an if/else or for each task: the form of the nested task does not offer them. */
export function taskAsNested(t: Task): NestedTask {
  return { task_key: t.task_key, description: t.description, retries: t.retries, retry: t.retry, timeout_seconds: t.timeout_seconds, type: t.type, config: t.config } as NestedTask;
}

/** Every task key a task claims: its own, plus the key of the task a for each loop repeats (both must be unique in the job). */
export function claimedKeys(t: Task): string[] {
  return t.type === "for_each" && t.config?.task ? [t.task_key, t.config.task.task_key] : [t.task_key];
}

/** `base`, or `base_2`, `base_3` ... when `used` already has it. */
export function uniqueKey(base: string, used: string[]): string {
  if (!used.includes(base)) return base;
  let n = 2;
  while (used.includes(`${base}_${n}`)) n++;
  return `${base}_${n}`;
}

export const INPUTS_MAX = 5000;
const REFERENCE = /^\{\{[^{}]+\}\}$/;

/** What is wrong with the inputs of a for each task, worded for the form; null when they are saveable. A literal must be a JSON array, a reference is resolved when the run reaches the task. */
export function inputsProblem(inputs: string): string | null {
  const s = inputs.trim();
  if (!s) return "Enter the inputs to loop over.";
  if (inputs.length > INPUTS_MAX) return `Inputs can be at most ${INPUTS_MAX} characters.`;
  if (REFERENCE.test(s)) return null;
  try { if (Array.isArray(JSON.parse(s))) return null; } catch { /* worded below */ }
  return "Enter a JSON array such as [\"a\", \"b\"], or a single reference such as {{tasks.lookup.values.countries}}.";
}

export function concurrencyProblem(n: number): string | null {
  return Number.isInteger(n) && n >= 1 && n <= 100 ? null : "Concurrency must be a whole number from 1 to 100.";
}

/** Jobs saved before a field existed come back without it; a for each task gets the full shape for the task it repeats too. Task settings the server withheld stay as they are. */
function taskDefaults(t: Task): Task {
  const full = { ...t, retries: t.retries ?? null, retry: t.retry ?? null, run_if: t.run_if ?? "all_success", outcomes: t.outcomes ?? {}, timeout_seconds: t.timeout_seconds ?? 0 } as Task;
  if (full.type !== "for_each" || !full.config?.task) return full;
  const n = full.config.task;
  return { ...full, config: { ...full.config, task: { ...n, description: n.description ?? "", retries: n.retries ?? null, retry: n.retry ?? null, timeout_seconds: n.timeout_seconds ?? 0 } as NestedTask } };
}

/** An empty task of `type`. Its key is blank until the user names it ("Unnamed task" on the canvas). */
export function blankTask(type: TaskType): Task {
  const common = { task_key: "", description: "", depends_on: [], retries: null, retry: null, run_if: "all_success" as const, outcomes: {}, timeout_seconds: 0 };
  switch (type) {
    case "dbt": return { ...common, type, config: { command: "build", select: null, exclude: null, full_refresh: false, vars: null, threads: null, run_on: null } };
    case "sql": return { ...common, type, config: { statement: "", engine: null, run_on: null } };
    case "shell": return { ...common, type, config: { command: "", run_on: null } };
    case "python": return { ...common, type, config: { code: "", parameters: [], run_on: null } };
    case "notebook": return { ...common, type, config: { notebook_id: "", parameters: {} } };
    case "run_job": return { ...common, type, config: { job_id: null, parameters: {} } };
    case "if_else": return { ...common, type, config: { left: "", op: "==", right: "" } };
    case "for_each": return { ...common, type, config: { inputs: "", concurrency: 1, task: taskAsNested(blankTask("python")) } };
    case "dashboard": return { ...common, type, config: { dashboard_id: "", subscribers: [], subject: "", use_filters: false, filter_values: {} } };
    case "quality": return { ...common, type, config: { suite_id: "", fail_on: "error" } };
    case "docintel": return { ...common, type, config: { project_id: "", path: "", pattern: "*", recursive: true, skip_processed: true, options: {} } };
  }
}

/** Jobs saved before a field existed come back without it; give every task the full shape. */
export function withDefaults(job: Job): Job {
  return {
    ...job,
    continuous: job.continuous ?? null,
    file_arrival: job.file_arrival ?? null,
    trigger_state: job.trigger_state ?? null,
    parameters: job.parameters ?? [],
    notifications: job.notifications?.destinations ? job.notifications : NO_NOTIFICATIONS,
    tasks: job.tasks.map(taskDefaults),
    default_retry: job.default_retry ?? null,
    timeout_seconds: job.timeout_seconds ?? 0,
  };
}

const stamp = () => {
  const d = new Date();
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
};

/** Payload for a freshly created job: named by time, empty (a pipeline starts with its one dbt task). */
export function newJobIn(kind: Kind): JobIn {
  const tasks: Task[] = kind === "pipeline" ? [{ ...blankTask("dbt"), task_key: "dbt_build" }] : [];
  return {
    name: `${kind === "pipeline" ? "New ETL pipeline" : "New Job"} ${stamp()}`, description: "", kind, tasks,
    schedule: null, continuous: null, file_arrival: null, parameters: [], notifications: NO_NOTIFICATIONS, tags: {}, max_concurrent: 1, default_retry: null, timeout_seconds: 0,
  };
}

export function draftFromJob(job: Job): Draft {
  return {
    name: job.name,
    description: job.description,
    kind: job.kind,
    tasks: job.tasks,
    tags: Object.entries(job.tags).map(([key, value]) => ({ key, value })),
    schedule: job.schedule,
    continuous: job.continuous,
    file_arrival: job.file_arrival,
    parameters: job.parameters,
    notifications: job.notifications,
    max_concurrent: job.max_concurrent,
    default_retry: job.default_retry,
    timeout_seconds: job.timeout_seconds,
  };
}

const blankToNull = (s: string | null) => (s && s.trim() ? s.trim() : null);

/** Normalises run_on; a missing key (jobs saved before remote targets existed) means this server. */
const runOnOf = (r: RunOn | null | undefined): RunOn | null => (!r ? null : "serverless" in r ? { serverless: r.serverless, dbt_target: null } : { host: r.host, dbt_target: r.dbt_target ?? null });

/** Includes `source` only when the task runs code from a Git folder. */
const sourceOf = (s: GitSource | null | undefined): { source?: GitSource } => (s ? { source: { type: "git", repo_id: s.repo_id, branch: s.branch.trim(), path: s.path.trim() } } : {});

/** The libraries of a Python or notebook task, left out when there are none (a task saved without them stays equal to one that never had the field). */
function librariesOf(libraries: Library[] | undefined): { libraries?: Library[] } {
  return libraries?.length ? { libraries } : {};
}

export function normalizeTask(t: Task): Task {
  const outcomes = Object.fromEntries(Object.entries(t.outcomes).filter(([k]) => t.depends_on.includes(k)));
  const base = { ...t, outcomes, retry: t.retries == null ? null : t.retry };
  switch (base.type) {
    case "dbt": {
      const c = base.config;
      return { ...base, config: { command: c.command, select: blankToNull(c.select), exclude: blankToNull(c.exclude), full_refresh: c.full_refresh, vars: blankToNull(c.vars), threads: c.threads, run_on: runOnOf(c.run_on), ...sourceOf(c.source) } };
    }
    case "sql": return { ...base, config: { statement: base.config.source ? "" : base.config.statement.trim(), engine: base.config.engine || null, run_on: runOnOf(base.config.run_on), ...sourceOf(base.config.source), ...(base.config.query_id && !base.config.source ? { query_id: base.config.query_id, params: base.config.params ?? {} } : {}) } };
    case "shell": return { ...base, config: { command: base.config.command.trim(), run_on: runOnOf(base.config.run_on) } };
    case "python": {
      const run_on = runOnOf(base.config.run_on);
      return { ...base, config: { code: base.config.code, parameters: base.config.parameters, run_on, ...(run_on ? {} : librariesOf(base.config.libraries)) } }; // libraries are installed on this server only
    }
    case "notebook": return { ...base, config: { notebook_id: base.config.source ? "" : base.config.notebook_id, parameters: base.config.parameters, ...sourceOf(base.config.source), ...librariesOf(base.config.libraries) } };
    case "run_job": return { ...base, config: { job_id: base.config.job_id, parameters: base.config.parameters } };
    case "if_else": return { ...base, config: { left: base.config.left.trim(), op: base.config.op, right: base.config.right.trim() } };
    case "dashboard": return { ...base, config: { ...base.config } };
    case "quality": return { ...base, config: { suite_id: base.config.suite_id, fail_on: base.config.fail_on } };
    case "docintel": return { ...base, config: { project_id: base.config.project_id, path: base.config.path.trim().replace(/\/+$/, ""), pattern: base.config.pattern.trim() || "*", recursive: base.config.recursive, skip_processed: base.config.skip_processed, options: base.config.options } };
    case "for_each": return { ...base, retries: null, retry: null, config: { inputs: base.config.inputs.trim(), concurrency: base.config.concurrency, task: taskAsNested(normalizeTask(nestedAsTask(base.config.task))) } };
  }
}

export function toPayload(d: Draft): JobIn {
  return {
    name: d.name.trim(),
    description: d.description,
    kind: d.kind,
    tasks: d.tasks.map(normalizeTask),
    schedule: d.schedule && { cron: d.schedule.cron.trim().split(/\s+/).join(" "), timezone: d.schedule.timezone, paused: d.schedule.paused },
    continuous: d.continuous,
    file_arrival: d.file_arrival && { ...d.file_arrival, path: d.file_arrival.path.trim() },
    parameters: d.parameters.filter((p) => p.name.trim()).map((p) => ({ name: p.name.trim(), default: p.default })),
    notifications: d.notifications,
    tags: Object.fromEntries(d.tags.filter((t) => t.key.trim()).map((t) => [t.key.trim(), t.value])),
    max_concurrent: d.max_concurrent,
    default_retry: d.default_retry,
    timeout_seconds: d.timeout_seconds,
  };
}

/** Payload that copies `job` under a new name. Triggers are not copied active: the clone starts paused so it never runs unannounced. */
export function cloneJobIn(job: Job): JobIn {
  const d = draftFromJob(withDefaults(job));
  return toPayload({
    ...d,
    name: `Clone of ${job.name}`,
    schedule: d.schedule ? { ...d.schedule, paused: true } : null,
    continuous: d.continuous ? { paused: true } : null,
    file_arrival: d.file_arrival ? { ...d.file_arrival, paused: true } : null,
  });
}

function gitProblem(s: GitSource, needsPath: boolean): string | null {
  if (!s.repo_id) return "Choose a Git folder.";
  if (!s.branch.trim()) return "Enter the branch to run.";
  if (needsPath && !s.path.trim()) return "Enter the file path in the repository.";
  return null;
}

/** First problem in one task the server would reject, worded for the form. Null when the task is saveable. */
export function taskProblem(t: Task, tasks: Task[], isNew: boolean): string | null {
  const used = tasks.filter((o) => isNew || o !== t).flatMap(claimedKeys);
  if (!TASK_KEY_PATTERN.test(t.task_key)) return t.task_key ? "Task name may use letters, digits, '_', '-' and '.' (up to 100 characters)." : "Enter a task name.";
  if (used.includes(t.task_key)) return "Another task already uses this name.";
  if (t.retries != null) { const e = retryErrors(toPolicy(t.retries, t.retry), "retries")[0]; if (e) return e; }
  switch (t.type) {
    case "sql":
      if (t.config.source) { const g = gitProblem(t.config.source, true); if (g) return g; }
      else if (!t.config.statement.trim()) return "Enter a SQL statement.";
      if (t.config.run_on && !("serverless" in t.config.run_on) && t.config.engine !== "duckdb" && t.config.engine !== "postgres") return "Choose DuckDB or PostgreSQL as the engine on the host.";
      break;
    case "shell":
      if (!t.config.command.trim()) return "Enter a shell command.";
      if (!t.config.run_on) return "Choose the host or serverless pool the shell command runs on.";
      break;
    case "python":
      if (!t.config.code.trim()) return "Enter the Python script.";
      break;
    case "notebook":
      if (t.config.source) { const g = gitProblem(t.config.source, true); if (g) return g; }
      else if (!t.config.notebook_id) return "Choose a notebook.";
      break;
    case "run_job":
      if (t.config.job_id == null) return "Choose the job to run.";
      break;
    case "dashboard":
      if (!t.config.dashboard_id) return "Choose a dashboard.";
      break;
    case "quality":
      if (!t.config.suite_id) return "Choose a quality suite.";
      break;
    case "docintel":
      if (!t.config.project_id) return "Choose a Document Intelligence project.";
      if (!/^[^./\s]+\.[^./\s]+\.[^./\s]+(\/.*)?$/.test(t.config.path.trim())) return "Enter the volume folder as catalog.schema.volume/folder.";
      break;
    case "if_else":
      if (!t.config.left.trim()) return "Enter the left operand of the condition.";
      break;
    case "for_each": {
      const e = inputsProblem(t.config.inputs) ?? concurrencyProblem(t.config.concurrency);
      if (e) return e;
      const inner = t.config.task;
      if (!TASK_KEY_PATTERN.test(inner.task_key)) return inner.task_key ? "The name of the task in the loop may use letters, digits, '_', '-' and '.' (up to 100 characters)." : "Enter a name for the task in the loop.";
      if (inner.task_key === t.task_key || used.includes(inner.task_key)) return "Another task already uses the name of the task in the loop.";
      const p = taskProblem(nestedAsTask(inner), [], true);
      return p ? `Task in the loop: ${p}` : null;
    }
    case "dbt": {
      const g = t.config.source ? gitProblem(t.config.source, false) : null;
      if (g) return g;
      if (t.config.threads != null && !(t.config.threads >= 1 && t.config.threads <= 16)) return "Threads must be between 1 and 16.";
      break;
    }
  }
  return null;
}

/** Keys of every task that (transitively) depends on `key`. */
export function descendants(tasks: Task[], key: string): string[] {
  const out: string[] = [];
  const queue = [key];
  while (queue.length) {
    const cur = queue.pop();
    for (const t of tasks) {
      if (t.depends_on.includes(cur as string) && !out.includes(t.task_key)) { out.push(t.task_key); queue.push(t.task_key); }
    }
  }
  return out;
}

/** `record` without `key`. */
export function without<V>(record: Record<string, V>, key: string): Record<string, V> {
  return Object.fromEntries(Object.entries(record).filter(([k]) => k !== key));
}
