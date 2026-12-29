// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { JobTarget } from "@/components/cloud/types";
import type { RetryOptions } from "@/components/retry/RetryPolicyEditor";
import type { ParamValue } from "@/components/sql/types";

export type Kind = "job" | "pipeline";

/** Remote execution target of a task; null means this server. A host is an SSH worker; a serverless pool starts workers on demand. */
export type HostRunOn = { host: string; dbt_target: "duckdb" | "postgres" | null };
export type ServerlessRunOn = { serverless: string; dbt_target: "duckdb" | null };
export type RunOn = HostRunOn | ServerlessRunOn;

/** Code that lives in a Git folder: each run checks `branch` out into a clean worktree. `path` is a file, or the project folder for dbt. */
export type GitSource = { type: "git"; repo_id: string; branch: string; path: string };

type DbtConfig = {
  command: string;
  select: string | null;
  exclude: string | null;
  full_refresh: boolean;
  vars: string | null;
  threads: number | null;
  run_on: RunOn | null;
  source?: GitSource | null;
};
/** `query_id` and `params` are set by Schedule in the SQL editor: the saved query the statement was copied from and the parameter values each run binds. */
type SqlConfig = { statement: string; engine: string | null; run_on: RunOn | null; source?: GitSource | null; query_id?: string; params?: Record<string, ParamValue> };
/** Shell tasks only run on a host; `run_on` is null only while the draft has no host chosen yet. */
type ShellConfig = { command: string; run_on: RunOn | null };
/** A library a Python or notebook task installs before it starts (Databricks shape): a PyPI requirement, a requirements file or a wheel, both workspace files. */
export type Library = { pypi: { package: string; repo?: string } } | { requirements: string } | { whl: string };
/** `parameters` are command line arguments (sys.argv[1:]). */
type PythonConfig = { code: string; parameters: string[]; run_on: RunOn | null; libraries?: Library[] };
type NotebookConfig = { notebook_id: string; parameters: Record<string, string>; run_on?: null; source?: GitSource | null; libraries?: Library[] };
type RunJobConfig = { job_id: number | null; parameters: Record<string, string>; run_on?: null };
export type Operator = "==" | "!=" | ">" | ">=" | "<" | "<=";
type IfElseConfig = { left: string; op: Operator; right: string; run_on?: null };
/** Refreshes a published dashboard and notifies its subscribers (destination ids or email addresses). E-mail subscribers get a PDF snapshot of `pdf_pages` (page ids; none means every page) unless `attach_pdf` is false. */
type DashboardConfig = { dashboard_id: string; subscribers: string[]; subject: string; use_filters: boolean; filter_values: Record<string, unknown>; attach_pdf?: boolean; pdf_pages?: string[]; run_on?: null };
/** Runs an expectation suite; the task fails when the suite does, so dependent tasks are skipped. `fail_on` "error" ignores warning severity failures. */
type QualityConfig = { suite_id: string; fail_on: "error" | "any"; run_on?: null };
/** Processes the files of a volume folder through a Document Intelligence project. `options` are the project's ProcessOptions overrides (empty: the project defaults). */
type DocIntelConfig = { project_id: string; path: string; pattern: string; recursive: boolean; skip_processed: boolean; options: Record<string, unknown>; run_on?: null };

export type RunIf = "all_success" | "at_least_one_success" | "none_failed" | "all_done" | "at_least_one_failed" | "all_failed";
export type Position = { x: number; y: number };

/** Job level default retry policy: the count of retries plus the shared options. */
export type JobRetry = { retries: number } & RetryOptions;

type TaskBase = {
  task_key: string;
  description: string;
  depends_on: string[];
  /** Retry count (0 to 9); null means the task follows the job default retry policy. */
  retries: number | null;
  /** Options of the retry policy; null whenever `retries` is null. */
  retry: RetryOptions | null;
  /** When a task runs relative to its upstream tasks. */
  run_if: RunIf;
  /** For upstream if/else tasks: which branch this task belongs to. */
  outcomes: Record<string, "true" | "false">;
  /** Seconds; 0 means no limit. */
  timeout_seconds: number;
  /** Place on the task canvas; absent until the task is moved or the graph is laid out. */
  position?: Position;
};

/** The task a for each loop runs once per input; it carries its own retry and timeout. */
type NestedBase = Pick<TaskBase, "task_key" | "description" | "retries" | "retry" | "timeout_seconds">;

/** Task types that run code; the ones a for each loop may repeat (neither if/else nor another for each). */
type Runnable<B> =
  | (B & { type: "dbt"; config: DbtConfig })
  | (B & { type: "sql"; config: SqlConfig })
  | (B & { type: "shell"; config: ShellConfig })
  | (B & { type: "python"; config: PythonConfig })
  | (B & { type: "notebook"; config: NotebookConfig })
  | (B & { type: "run_job"; config: RunJobConfig })
  | (B & { type: "dashboard"; config: DashboardConfig })
  | (B & { type: "quality"; config: QualityConfig })
  | (B & { type: "docintel"; config: DocIntelConfig });

export type NestedTask = Runnable<NestedBase>;

/** `inputs` is a JSON array as text or a reference such as {{tasks.lookup.values.countries}}; `task` runs once per entry, up to `concurrency` at a time. */
type ForEachConfig = { inputs: string; concurrency: number; task: NestedTask; run_on?: null };

export type Task =
  | Runnable<TaskBase>
  | (TaskBase & { type: "if_else"; config: IfElseConfig })
  | (TaskBase & { type: "for_each"; config: ForEachConfig });

export type TaskType = Task["type"];

export const TASK_TYPE_LABEL: Record<TaskType, string> = {
  dbt: "dbt", sql: "SQL", shell: "Shell", python: "Python script", notebook: "Notebook", run_job: "Run job", if_else: "If/else condition", for_each: "For each", dashboard: "Dashboard", quality: "Quality gate", docintel: "Document Intelligence",
};

export const RUN_IF_LABEL: Record<RunIf, string> = {
  all_success: "All succeeded",
  at_least_one_success: "At least one succeeded",
  none_failed: "None failed",
  all_done: "All done",
  at_least_one_failed: "At least one failed",
  all_failed: "All failed",
};

export type Schedule = { cron: string; timezone: string; paused: boolean };
type Continuous = { paused: boolean };
type FileArrival = { path: string; min_interval_seconds: number; wait_seconds: number; paused: boolean };
export type JobParameter = { name: string; default: string };
export type NotificationEvent = "start" | "success" | "failure";
export type Notifications = {
  destinations: { destination_id: string; events: NotificationEvent[] }[];
  mute_skipped: boolean;
  mute_canceled: boolean;
};
/** What the file arrival watcher last saw; the list of known files stays on the server. */
type TriggerState = { last_check?: number; last_fired?: number; last_error?: string | null; last_files?: string[] };

type RecentRun = { id: number; status: string; start_time: number | null; end_time: number | null; created_at: number };

export type IdentityKind = "user" | "service_principal";
export type RunAsOption = { username: string; display_name: string; kind: IdentityKind; self: boolean };

export type Job = {
  id: number;
  name: string;
  description: string;
  kind: Kind;
  owner: string;
  created_by: string | null;
  tasks: Task[];
  schedule: Schedule | null;
  continuous: Continuous | null;
  file_arrival: FileArrival | null;
  trigger_state: TriggerState | null;
  parameters: JobParameter[];
  notifications: Notifications;
  tags: Record<string, string>;
  max_concurrent: number;
  /** Retry policy of tasks that do not set their own; null means those tasks do not retry. */
  default_retry: JobRetry | null;
  /** Explicit run as username; null means whoever starts the run (schedules and triggers run as the owner). */
  run_as: string | null;
  run_as_kind: IdentityKind | null;
  run_as_display: string | null;
  /** Seconds before a run is stopped; 0 means no limit. */
  timeout_seconds: number;
  favorite: boolean;
  /** False for a job the signed-in person neither owns nor administers: the server withholds its task configuration and refuses to change or delete it. */
  can_manage: boolean;
  /** CAN MANAGE RUN or more: the person may run the job, cancel and repair its runs and read their logs. */
  can_run: boolean;
  created_at: number;
  updated_at: number;
  next_run_at: number | null;
  recent_runs: RecentRun[];
};

export type JobIn = {
  name: string;
  description: string;
  kind: Kind;
  tasks: Task[];
  schedule: Schedule | null;
  continuous?: Continuous | null;
  file_arrival?: FileArrival | null;
  parameters?: JobParameter[];
  notifications?: Notifications;
  tags: Record<string, string>;
  max_concurrent: number;
  default_retry?: JobRetry | null;
  /** Omitted or null on update keeps the current value; clearing goes through the run-as endpoint. */
  run_as?: string | null;
  /** Seconds before a run is stopped; 0 means no limit. */
  timeout_seconds: number;
};

export type Meta = {
  user: string;
  engines: string[];
  tags: string[];
  timezones: string[];
  dbt_commands: string[];
  run_as: string[];
  /** Hosts a task can run on. */
  hosts: JobTarget[];
  /** Serverless pools a task can run on. */
  serverless_pools: { id: string; name: string; kind: string }[];
  /** Identities the signed-in person may pick as the run as of a job. */
  run_as_options: RunAsOption[];
};

export type ResultTable = { title: string; columns: string[]; rows: (string | number | boolean | null)[][]; total: number; truncated: boolean };

export type DocIntelFileField = { name: string; value: unknown; confidence: number | null; status: "found" | "missing" | "ambiguous" };
export type DocIntelFile = {
  ref: string; name: string; status: string; document_id: string | null; run_id: string | null;
  labels: { label: string; confidence: number }[]; unknown: boolean; fields: DocIntelFileField[]; confidence: number | null; outcome: string | null; needs_review: boolean; error: string | null;
};
/** What a docintel task stored: the batch it ran and one entry per file. */
export type DocIntelTaskResult = { project_id: string; batch_id: string; total: number; truncated: boolean; files: DocIntelFile[] };

export type IterationCounts = { total: number; pending: number; running: number; success: number; failed: number; cancelled: number; skipped: number };

/** One pass of a for each loop. Its log is read through the task log endpoint under `task_key` (for example `process#3`). */
export type Iteration = {
  index: number;
  task_key: string;
  status: string;
  attempt: number;
  start_time: number | null;
  end_time: number | null;
  error: string | null;
  /** The iteration's JSON value. */
  input: unknown;
  /** Task values this iteration stored. */
  values: Record<string, string>;
};

export type IterationPage = { total: number; counts: IterationCounts; offset: number; limit: number; items: Iteration[] };

/** Structured result a task stored: result tables, task values for downstream tasks, a condition outcome, a nested run. */
type TaskResult = {
  tables?: ResultTable[];
  values?: Record<string, string>;
  condition?: boolean;
  child_run_id?: number;
  note?: string;
  docintel?: DocIntelTaskResult;
};

export type Attempt = {
  attempt: number;
  started_at: number;
  ended_at: number | null;
  status: "running" | "success" | "failed" | "cancelled";
  error: string | null;
  /** Milliseconds waited before this attempt started; 0 for the first. */
  delay_ms: number;
  /** Epoch ms the next attempt is scheduled; set while the task waits in backoff after this failed attempt. */
  retry_at: number | null;
  /** Why no further attempt follows a failed last attempt. */
  retry_note: string | null;
};

export type TaskRun = {
  run_id: number;
  task_key: string;
  type: TaskType;
  depends_on: string[];
  config: Task["config"];
  /** Effective retry count, frozen when the run started. */
  retries: number;
  retry: RetryOptions | null;
  status: string;
  /** Current or last attempt number. */
  attempt: number;
  attempts: Attempt[];
  start_time: number | null;
  end_time: number | null;
  dbt_run_id: number | null;
  error: string | null;
  description?: string;
  run_if?: RunIf;
  outcomes?: Record<string, "true" | "false">;
  timeout_seconds?: number;
  position?: Position;
  /** Absent on run lists; present on a single run. */
  output?: TaskResult | null;
  /** Only on a for each task: how many of its iterations are in each status. */
  iterations?: IterationCounts;
};

type RunTrigger = "manual" | "scheduled" | "continuous" | "file_arrival" | "run_job" | "git_push";

export type RunGit = {
  push?: { repo_id: string; branch: string; sha: string; provider: string; pusher: string | null };
  tasks?: { task_key: string; repo_id: string; repo: string; branch: string; sha: string; path: string }[];
};

export type Run = {
  id: number;
  job_id: number;
  job_name: string;
  kind: Kind;
  trigger: RunTrigger;
  status: string;
  /** Identity the run executed as. */
  run_as: string;
  run_as_kind: IdentityKind | null;
  /** Who started the run; null for schedules and triggers. */
  started_by: string | null;
  created_at: number;
  start_time: number | null;
  end_time: number | null;
  error: string | null;
  /** True when the person can view the job but not manage it: the server blanked task configuration and parameter values. */
  redacted: boolean;
  /** CAN MANAGE RUN or more on the job: logs, cancel and repair are open to this person. */
  can_run: boolean;
  /** Job parameters this run used (defaults with any override from Run now or a repair). */
  parameters: Record<string, string>;
  /** Commits the run's Git folder tasks ran from, and the push that started the run (if any). */
  git?: RunGit | null;
  tasks: TaskRun[];
};

type DbtNode = {
  unique_id: string;
  name: string;
  resource_type: string;
  status: string;
  execution_time: number | null;
  message: string | null;
  rows_affected: number | null;
  failures: number | null;
};

export type DbtRun = {
  id: number;
  command: string;
  status: string;
  summary: { counts: Record<string, number>; total: number; elapsed_time: number | null };
  nodes: DbtNode[];
  log: string;
};

export const isActive = (status: string) => status === "pending" || status === "running";

export const startOf = (r: { start_time: number | null; created_at: number }) => r.start_time ?? r.created_at;

export const runDuration = (r: { start_time: number | null; end_time: number | null; status: string }, now: number) =>
  r.start_time == null ? null : (r.end_time ?? (isActive(r.status) ? now : r.start_time)) - r.start_time;

const TRIGGER_LABEL: Record<string, string> = {
  manual: "Manual", scheduled: "Scheduled", continuous: "Continuous", file_arrival: "File arrival", run_job: "Run job task", git_push: "Git push",
};
export const triggerLabel = (t: string) => TRIGGER_LABEL[t] ?? t;
