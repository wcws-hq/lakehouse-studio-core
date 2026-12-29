// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import Link from "next/link";
import { ExternalLink, Plus, X } from "lucide-react";
import { IconButton, Input, Select, TextArea } from "@/components/shell";
import { LearnMore } from "@/components/help/LearnMore";
import { RetryPolicyEditor } from "@/components/retry/RetryPolicyEditor";
import { FormRow } from "./FormRow";
import { KeyValueRows, type KV } from "./KeyValueRows";
import { GitSourceRows } from "./GitSource";
import { LibrariesField } from "./Libraries";
import { RunOnFields } from "./RunOn";
import { TASK_TYPES } from "./taskTypes";
import { INPUTS_MAX, blankTask, concurrencyProblem, descendants, inputsProblem, without } from "./draft";
import { JOB_RETRY, fromPolicy, toPolicy } from "./retryAdapter";
import { Segmented } from "./ui";
import { RUN_IF_LABEL, TASK_TYPE_LABEL, type JobParameter, type Meta, type Operator, type RunIf, type Task } from "./types";

const SELECTABLE = ["seed", "snapshot", "run", "test", "build", "compile", "source freshness"];
const FULL_REFRESH = ["seed", "run", "build"];
const OPERATORS: Operator[] = ["==", "!=", ">", ">=", "<", "<="];
const REF_HINT = "Insert job parameters and values set by upstream tasks with {{job.parameters.name}} and {{tasks.task_name.values.name}}.";
const LOOP_HINT = "{{input}} is the value of the current input (an object or array as JSON text) and {{input.key}} is a field of an object input.";

/** Lists the other jobs, notebooks and dashboards a task can point at. */
export type TaskRefs = {
  jobs: { id: number; name: string; parameters: JobParameter[] }[];
  notebooks: { id: string; name: string; path: string }[];
  dashboards: { id: string; name: string }[];
  suites: { id: string; name: string; table_fqn: string }[];
  projects: { id: string; name: string }[];
};

/** Only tasks that can be interrupted accept a timeout; notebooks, nested runs and conditions cannot (the server also refuses a SQL statement on an engine other than DuckDB). */
function supportsTimeout(t: Task): boolean {
  return t.type === "dbt" || t.type === "python" || t.type === "shell" || t.type === "sql" || t.type === "for_each";
}

const toRows = (r: Record<string, string>): KV[] => Object.entries(r).map(([key, value]) => ({ key, value }));
const toRecord = (rows: KV[]): Record<string, string> => Object.fromEntries(rows.filter((r) => r.key.trim()).map((r) => [r.key.trim(), r.value]));

/** Key/value rows that keep their blank rows locally and report only the named ones. */
function RecordRows({ value, onChange, keyOptions, addLabel }: { value: Record<string, string>; onChange: (r: Record<string, string>) => void; keyOptions?: { value: string; label: string }[]; addLabel: string }) {
  const [rows, setRows] = useState<KV[]>(() => toRows(value));
  return <KeyValueRows rows={rows} keyOptions={keyOptions} addLabel={addLabel} secrets onChange={(next) => { setRows(next); onChange(toRecord(next)); }} />;
}

/** JSON array of strings, kept as text so a half-typed value does not get rewritten under the cursor. */
function ArgsField({ value, onChange }: { value: string[]; onChange: (v: string[]) => void }) {
  const [text, setText] = useState(() => (value.length ? JSON.stringify(value) : ""));
  const [bad, setBad] = useState(false);
  return (
    <>
      <TextArea className="mono min-h-[72px]" spellCheck={false} value={text} invalid={bad} placeholder={'["-f", "/path/to/file.csv"]'}
        onChange={(e) => {
          setText(e.target.value);
          if (!e.target.value.trim()) { setBad(false); onChange([]); return; }
          try {
            const parsed: unknown = JSON.parse(e.target.value);
            if (!Array.isArray(parsed) || parsed.some((p) => typeof p !== "string")) throw new Error("not a string array");
            setBad(false);
            onChange(parsed as string[]);
          } catch { setBad(true); }
        }} />
      {bad && <div className="mt-1 text-[12px] text-[var(--err)]">Enter a JSON array of strings.</div>}
    </>
  );
}

function Dependencies({ task, tasks, selfKey, onChange }: { task: Task; tasks: Task[]; selfKey: string; onChange: (deps: string[], outcomes: Task["outcomes"]) => void }) {
  const blocked = descendants(tasks, selfKey);
  const candidates = tasks.filter((t) => t.task_key !== selfKey && !blocked.includes(t.task_key) && !task.depends_on.includes(t.task_key));
  const byKey = (k: string) => tasks.find((t) => t.task_key === k);
  const remove = (k: string) => {
    const rest = without(task.outcomes, k);
    onChange(task.depends_on.filter((d) => d !== k), rest);
  };
  return (
    <div className="space-y-2">
      {task.depends_on.map((d) => (
        <div key={d} className="flex items-center gap-2">
          <span className="flex h-8 min-w-0 max-w-[260px] items-center truncate rounded border border-[var(--border)] px-3">{d}</span>
          {byKey(d)?.type === "if_else" && (
            <Select<string> className="w-[120px]" value={task.outcomes[d] ?? "true"} aria-label={`Branch of ${d}`}
              onChange={(v) => onChange(task.depends_on, { ...task.outcomes, [d]: v === "false" ? "false" : "true" })}
              options={[{ value: "true", label: "true" }, { value: "false", label: "false" }]} />
          )}
          <IconButton label={`Remove dependency ${d}`} icon={<X />} onClick={() => remove(d)} />
        </div>
      ))}
      {candidates.length > 0 ? (
        <Select<string> className="w-full max-w-[320px]" value={null} placeholder={task.depends_on.length ? "Add another dependency" : "Select upstream tasks"}
          prefix={<Plus size={14} className="text-[var(--muted)]" />}
          onChange={(k) => onChange([...task.depends_on, k], byKey(k)?.type === "if_else" ? { ...task.outcomes, [k]: "true" } : task.outcomes)}
          options={candidates.map((c) => ({ value: c.task_key, label: c.task_key }))} />
      ) : task.depends_on.length === 0 ? <div className="pt-1.5 text-[var(--muted)]">No other tasks to depend on.</div> : null}
    </div>
  );
}

/** Configuration form of one task, shown under the task graph. Controlled: `onChange` receives the whole updated task. */
export function TaskPanel({ task, tasks, originalKey, usedKeys, meta, refs, onChange, onDepends }: {
  task: Task; tasks: Task[];
  /** Key the task has in the saved job; null for a task that is being created. Lets the name be edited without losing its identity. */
  originalKey: string | null;
  /** Task keys that are taken: the other tasks of the job and the tasks inside for each loops. */
  usedKeys: string[];
  meta: Meta; refs: TaskRefs;
  onChange: (t: Task) => void;
  /** Omitted for the task inside a for each loop: it has no upstream tasks of its own. */
  onDepends?: (deps: string[], outcomes: Task["outcomes"]) => void;
}) {
  const nested = !onDepends;
  const nameBad = task.task_key !== "" && !/^[A-Za-z0-9_.-]{1,100}$/.test(task.task_key);
  const taken = task.task_key !== "" && usedKeys.includes(task.task_key);
  const refHint = nested ? `${REF_HINT} ${LOOP_HINT}` : REF_HINT;
  const inputsBad = task.type === "for_each" ? inputsProblem(task.config.inputs) : null;
  const concurrencyBad = task.type === "for_each" ? concurrencyProblem(task.config.concurrency) : null;
  const rowKey = `${task.type}:${originalKey ?? "new"}`;

  function setType(type: Task["type"]) {
    if (type === task.type) return;
    const { task_key, description, depends_on, outcomes, retries, retry, run_if, position } = task;
    const keep = type === "for_each" ? { retries: null, retry: null } : { retries, retry }; // a for each task retries through the task it repeats
    onChange({ ...blankTask(type), task_key, description, depends_on, outcomes, ...keep, run_if, position } as Task);
  }

  return (
    <div className="px-6 py-3 max-sm:px-3">
      {nested && (
        <FormRow label="Parameters">
          <p className="pt-[7px] text-[var(--muted)]">This task runs once for every input of the For each task. {LOOP_HINT} Task values it sets are collected by the For each task: downstream tasks read them as {"{{tasks."}{task.task_key || "name"}{".values.name}}"}, one entry per input.</p>
        </FormRow>
      )}
      <FormRow label="Task name" required>
        <Input aria-label="Task name" wrapperClassName="w-full" placeholder={nested ? "for example process_item" : "for example load_orders"} value={task.task_key} invalid={nameBad || taken}
          onChange={(e) => onChange({ ...task, task_key: e.target.value })} />
        {(nameBad || taken) && <div className="mt-1 text-[12px] text-[var(--err)]">{nameBad ? "Use letters, digits, '_', '-' and '.' (up to 100 characters)." : "Another task already uses this name."}</div>}
      </FormRow>
      <FormRow label="Type" required>
        <Select<Task["type"]> className="w-full" value={task.type} onChange={setType}
          options={TASK_TYPES.filter((t) => !nested || (t.type !== "for_each" && t.type !== "if_else")).map((t) => ({ value: t.type, label: t.label }))} />
      </FormRow>

      {task.type === "sql" && (
        <>
          <GitSourceRows type="sql" source={task.config.source} onChange={(source) => onChange({ ...task, config: { ...task.config, source, run_on: source ? null : task.config.run_on } })} />
          {!task.config.source && (
            <FormRow label="SQL statement" required hint={refHint}>
              <TextArea className="mono min-h-[140px]" spellCheck={false} value={task.config.statement} placeholder="select * from sales_by_franchise"
                onChange={(e) => onChange({ ...task, config: { ...task.config, statement: e.target.value } })} />
              <div className="mt-1 text-[12px] text-[var(--muted)]">The first result row becomes task values named after its columns.</div>
            </FormRow>
          )}
          {!task.config.source && <RunOnFields task={task} hosts={meta.hosts} pools={meta.serverless_pools} localEngines={meta.engines} onChange={onChange} />}
        </>
      )}

      {task.type === "dbt" && (
        <>
          <GitSourceRows type="dbt" source={task.config.source} onChange={(source) => onChange({ ...task, config: { ...task.config, source, run_on: source ? null : task.config.run_on } })} />
          <FormRow label="Command" required>
            <Select<string> className="w-full" value={task.config.command}
              onChange={(command) => onChange({ ...task, config: {
                ...task.config, command,
                select: SELECTABLE.includes(command) ? task.config.select : null,
                exclude: SELECTABLE.includes(command) ? task.config.exclude : null,
                full_refresh: FULL_REFRESH.includes(command) && task.config.full_refresh,
              } })}
              options={meta.dbt_commands.map((c) => ({ value: c, label: `dbt ${c}` }))} />
          </FormRow>
          {SELECTABLE.includes(task.config.command) && (
            <>
              <FormRow label="Select" hint="Node selection, for example tag:daily or my_model+">
                <Input className="mono" wrapperClassName="w-full" value={task.config.select ?? ""} placeholder="All resources"
                  onChange={(e) => onChange({ ...task, config: { ...task.config, select: e.target.value || null } })} />
              </FormRow>
              <FormRow label="Exclude">
                <Input className="mono" wrapperClassName="w-full" value={task.config.exclude ?? ""}
                  onChange={(e) => onChange({ ...task, config: { ...task.config, exclude: e.target.value || null } })} />
              </FormRow>
            </>
          )}
          {FULL_REFRESH.includes(task.config.command) && (
            <FormRow label="Full refresh">
              <label className="flex h-8 items-center gap-2">
                <input type="checkbox" checked={task.config.full_refresh} onChange={(e) => onChange({ ...task, config: { ...task.config, full_refresh: e.target.checked } })} />
                Rebuild incremental models and tables from scratch
              </label>
            </FormRow>
          )}
          <FormRow label="Vars" hint={`YAML or JSON mapping passed to --vars. ${refHint}`}>
            <Input className="mono" wrapperClassName="w-full" value={task.config.vars ?? ""} placeholder="{min_order_amount: 20}"
              onChange={(e) => onChange({ ...task, config: { ...task.config, vars: e.target.value || null } })} />
          </FormRow>
          <FormRow label="Threads" hint="1 to 16, blank uses the dbt profile default">
            <Input type="number" min={1} max={16} wrapperClassName="w-28" value={task.config.threads ?? ""}
              onChange={(e) => onChange({ ...task, config: { ...task.config, threads: e.target.value === "" ? null : Number(e.target.value) } })} />
          </FormRow>
          {!task.config.source && <RunOnFields task={task} hosts={meta.hosts} pools={meta.serverless_pools} localEngines={meta.engines} onChange={onChange} />}
        </>
      )}

      {task.type === "shell" && (
        <>
          <FormRow label="Command" required hint={`Runs on the selected host over SSH or on the selected serverless pool. Print @@task_value name=value to pass a value downstream. ${refHint}`}>
            <TextArea className="mono min-h-[110px]" spellCheck={false} value={task.config.command} placeholder="df -h"
              onChange={(e) => onChange({ ...task, config: { ...task.config, command: e.target.value } })} />
          </FormRow>
          <RunOnFields task={task} hosts={meta.hosts} pools={meta.serverless_pools} localEngines={meta.engines} onChange={onChange} />
        </>
      )}

      {task.type === "python" && (
        <>
          <FormRow label="Script" required hint="job_parameters (a dict) and task_values.set(name, value) are available. Locally the script runs in an isolated kernel.">
            <TextArea className="mono min-h-[160px]" spellCheck={false} value={task.config.code} placeholder={"print(job_parameters)"}
              onChange={(e) => onChange({ ...task, config: { ...task.config, code: e.target.value } })} />
          </FormRow>
          <FormRow label="Parameters" hint={`Command line arguments as a JSON array (sys.argv[1:]).${nested ? ` ${LOOP_HINT}` : ""}`}>
            <ArgsField key={rowKey} value={task.config.parameters} onChange={(parameters) => onChange({ ...task, config: { ...task.config, parameters } })} />
          </FormRow>
          {!task.config.run_on && (
            <FormRow label="Libraries" hint="Installed before the script starts, on this server. One per line: a package such as requests==2.32.3, -r followed by a requirements file in the workspace, or the path of a wheel in the workspace. Your administrator's package policy applies.">
              <LibrariesField key={rowKey} value={task.config.libraries} onChange={(libraries) => onChange({ ...task, config: { ...task.config, libraries } })} />
            </FormRow>
          )}
          <RunOnFields task={task} hosts={meta.hosts} pools={meta.serverless_pools} localEngines={meta.engines} onChange={onChange} />
        </>
      )}

      {task.type === "notebook" && (
        <>
          <GitSourceRows type="notebook" source={task.config.source} onChange={(source) => onChange({ ...task, config: { ...task.config, source } })} />
          {!task.config.source && <FormRow label="Notebook" required>
            <Select<string> className="w-full" value={task.config.notebook_id || null} placeholder="Select a notebook"
              onChange={(notebook_id) => onChange({ ...task, config: { ...task.config, notebook_id } })}
              options={refs.notebooks.map((n) => ({ value: n.id, label: n.name, description: n.path }))} />
            {task.config.notebook_id && (
              <Link href={`/workspace/notebook/${task.config.notebook_id}`} className="mt-1 inline-flex items-center gap-1 text-[12px] text-[var(--link)] hover:underline">
                Open notebook <ExternalLink size={12} />
              </Link>
            )}
            {refs.notebooks.length === 0 && <div className="mt-1 text-[12px] text-[var(--muted)]">There are no notebooks yet. Create one in the Workspace.</div>}
          </FormRow>}
          <FormRow label="Parameters" hint={`Override notebook widget values. Job parameters are passed to the widgets of the same name. ${refHint}`}>
            <RecordRows key={rowKey} value={task.config.parameters} addLabel="Add parameter" onChange={(parameters) => onChange({ ...task, config: { ...task.config, parameters } })} />
          </FormRow>
          <FormRow label="Libraries" hint="Installed before the notebook starts. One per line: a package such as requests==2.32.3, -r followed by a requirements file in the workspace, or the path of a wheel in the workspace. Your administrator's package policy applies.">
            <LibrariesField key={rowKey} value={task.config.libraries} onChange={(libraries) => onChange({ ...task, config: { ...task.config, libraries } })} />
          </FormRow>
        </>
      )}

      {task.type === "run_job" && (
        <>
          <FormRow label="Job" required>
            <Select<string> className="w-full" value={task.config.job_id == null ? null : String(task.config.job_id)} placeholder="Select a job"
              onChange={(id) => onChange({ ...task, config: { job_id: Number(id), parameters: {} } })}
              options={refs.jobs.map((j) => ({ value: String(j.id), label: j.name, description: `ID ${j.id}` }))} />
            {task.config.job_id != null && (
              <Link href={`/jobs/${task.config.job_id}`} className="mt-1 inline-flex items-center gap-1 text-[12px] text-[var(--link)] hover:underline">
                Open job <ExternalLink size={12} />
              </Link>
            )}
          </FormRow>
          {task.config.job_id != null && (refs.jobs.find((j) => j.id === task.config.job_id)?.parameters.length ?? 0) > 0 && (
            <FormRow label="Job parameters" hint={`Override the nested job's parameters for this run. ${refHint}`}>
              <RecordRows key={`${rowKey}:${task.config.job_id}`} value={task.config.parameters} addLabel="Add parameter"
                keyOptions={refs.jobs.find((j) => j.id === task.config.job_id)?.parameters.map((p) => ({ value: p.name, label: p.name }))}
                onChange={(parameters) => onChange({ ...task, config: { ...task.config, parameters } })} />
            </FormRow>
          )}
        </>
      )}

      {task.type === "if_else" && (
        <FormRow label="Condition" required hint={`Both sides are compared as numbers when they look like numbers, otherwise as text. ${REF_HINT}`}>
          <div className="flex items-center gap-2">
            <Input aria-label="Left operand" wrapperClassName="min-w-0 flex-1" value={task.config.left} placeholder="{{tasks.extract.values.n}}"
              onChange={(e) => onChange({ ...task, config: { ...task.config, left: e.target.value } })} />
            <Select<Operator> className="w-[84px] min-w-0" value={task.config.op} aria-label="Operator" options={OPERATORS.map((o) => ({ value: o, label: o }))}
              onChange={(op) => onChange({ ...task, config: { ...task.config, op } })} />
            <Input aria-label="Right operand" wrapperClassName="min-w-0 flex-1" value={task.config.right} placeholder="10"
              onChange={(e) => onChange({ ...task, config: { ...task.config, right: e.target.value } })} />
          </div>
        </FormRow>
      )}

      {task.type === "dashboard" && (
        <>
          <FormRow label="Dashboard" required>
            <Select<string> className="w-full" value={task.config.dashboard_id || null} placeholder="Select a dashboard"
              onChange={(dashboard_id) => onChange({ ...task, config: { ...task.config, dashboard_id } })}
              options={refs.dashboards.map((d) => ({ value: d.id, label: d.name }))} />
            {task.config.dashboard_id && (
              <Link href={`/dashboards/${task.config.dashboard_id}`} className="mt-1 inline-flex items-center gap-1 text-[12px] text-[var(--link)] hover:underline">
                Open dashboard <ExternalLink size={12} />
              </Link>
            )}
          </FormRow>
          <FormRow label="Subscribers" hint="One notification destination id or email address per line.">
            <TextArea className="min-h-[64px]" value={task.config.subscribers.join("\n")}
              onChange={(e) => onChange({ ...task, config: { ...task.config, subscribers: e.target.value.split("\n") } })} />
          </FormRow>
          <FormRow label="Subject">
            <Input wrapperClassName="w-full" value={task.config.subject} onChange={(e) => onChange({ ...task, config: { ...task.config, subject: e.target.value } })} />
          </FormRow>
        </>
      )}

      {task.type === "quality" && (
        <>
          <FormRow label="Suite" required hint="The suite runs when this task starts; the task fails when the suite does, so tasks that depend on it are skipped.">
            <Select<string> className="w-full" value={task.config.suite_id || null} placeholder="Select a quality suite"
              onChange={(suite_id) => onChange({ ...task, config: { ...task.config, suite_id } })}
              options={refs.suites.map((s) => ({ value: s.id, label: `${s.name} (${s.table_fqn})` }))} />
            {task.config.suite_id && (
              <Link href={`/quality?suite=${encodeURIComponent(task.config.suite_id)}`} className="mt-1 inline-flex items-center gap-1 text-[12px] text-[var(--link)] hover:underline">
                Open suite <ExternalLink size={12} />
              </Link>
            )}
          </FormRow>
          <FormRow label="Fail the task on" hint="Warning severity expectations never fail the task unless you choose any failure.">
            <Select<"error" | "any"> className="w-full max-w-[320px]" value={task.config.fail_on} aria-label="Fail the task on"
              onChange={(fail_on) => onChange({ ...task, config: { ...task.config, fail_on } })}
              options={[{ value: "error", label: "Error severity failures" }, { value: "any", label: "Any failure" }]} />
          </FormRow>
        </>
      )}

      {task.type === "docintel" && (
        <>
          <FormRow label="Project" required hint="Files are processed with the project's default schema, taxonomy and policy.">
            <Select<string> className="w-full" value={task.config.project_id || null} placeholder="Select a Document Intelligence project"
              onChange={(project_id) => onChange({ ...task, config: { ...task.config, project_id } })}
              options={refs.projects.map((p) => ({ value: p.id, label: p.name }))} />
            {task.config.project_id && (
              <Link href={`/docintel/${encodeURIComponent(task.config.project_id)}`} className="mt-1 inline-flex items-center gap-1 text-[12px] text-[var(--link)] hover:underline">
                Open project <ExternalLink size={12} />
              </Link>
            )}
          </FormRow>
          <FormRow label="Volume folder" required hint="catalog.schema.volume/folder. Combine with a file arrival trigger on the job to process new files as they land.">
            <Input wrapperClassName="w-full" className="mono" value={task.config.path} placeholder="main.docs.inbox/invoices" aria-label="Volume folder"
              onChange={(e) => onChange({ ...task, config: { ...task.config, path: e.target.value } })} />
          </FormRow>
          <FormRow label="File pattern" hint="A glob on the file name, for example *.pdf.">
            <Input wrapperClassName="w-full max-w-[240px]" className="mono" value={task.config.pattern} aria-label="File pattern"
              onChange={(e) => onChange({ ...task, config: { ...task.config, pattern: e.target.value } })} />
          </FormRow>
          <FormRow label="Folder scan">
            <div className="flex flex-col gap-2">
              <label className="inline-flex items-center gap-2"><input type="checkbox" checked={task.config.recursive} onChange={(e) => onChange({ ...task, config: { ...task.config, recursive: e.target.checked } })} />Include sub folders</label>
              <label className="inline-flex items-center gap-2"><input type="checkbox" checked={task.config.skip_processed} onChange={(e) => onChange({ ...task, config: { ...task.config, skip_processed: e.target.checked } })} />Skip files that already have a result for the same versions</label>
              <label className="inline-flex items-center gap-2"><input type="checkbox" checked={task.config.options.dry_run === true} onChange={(e) => onChange({ ...task, config: { ...task.config, options: { ...task.config.options, dry_run: e.target.checked } } })} />Dry run: decide without taking actions or creating review items</label>
            </div>
          </FormRow>
        </>
      )}

      {task.type === "for_each" && (
        <>
          <FormRow label="Inputs" required hint={`A JSON array such as ["a", "b"] or [{"table": "sales"}], or a reference to one: {{tasks.lookup.values.countries}} or {{job.parameters.names}}. The task in the loop runs once for every entry.`}>
            <TextArea className="mono min-h-[96px]" spellCheck={false} aria-label="Inputs" maxLength={INPUTS_MAX} invalid={inputsBad !== null && task.config.inputs.trim() !== ""} value={task.config.inputs}
              placeholder={'["a", "b"] or {{tasks.lookup.values.countries}}'}
              onChange={(e) => onChange({ ...task, config: { ...task.config, inputs: e.target.value } })} />
            <div className="mt-1 flex items-start justify-between gap-3 text-[12px]">
              <span className="min-w-0 text-[var(--err)]">{task.config.inputs.trim() !== "" && inputsBad}</span>
              <span className="tnum shrink-0 text-[var(--muted)]">{task.config.inputs.length} / {INPUTS_MAX}</span>
            </div>
          </FormRow>
          <FormRow label="Concurrency" required hint="How many iterations run at the same time, from 1 to 100.">
            <Input type="number" min={1} max={100} aria-label="Concurrency" wrapperClassName="w-28" value={task.config.concurrency || ""} invalid={concurrencyBad !== null}
              onChange={(e) => onChange({ ...task, config: { ...task.config, concurrency: e.target.value === "" ? 0 : Math.floor(Number(e.target.value)) } })} />
            {concurrencyBad && <div className="mt-1 text-[12px] text-[var(--err)]">{concurrencyBad}</div>}
          </FormRow>
          <FormRow label="Task in the loop" hint="Select the task inside the For each box on the graph to edit it. Its retries are set there, not on the For each task.">
            <div className="flex h-8 items-center gap-2">
              <span className="min-w-0 truncate font-medium" title={task.config.task.task_key}>{task.config.task.task_key || "Unnamed task"}</span>
              <span className="shrink-0 text-[var(--muted)]">{TASK_TYPE_LABEL[task.config.task.type]}</span>
            </div>
          </FormRow>
        </>
      )}

      {onDepends && (
        <>
          <FormRow label="Depends on" hint={task.depends_on.length === 0 ? "You can also draw a line between two tasks on the graph." : undefined}>
            <Dependencies task={task} tasks={tasks} selfKey={originalKey ?? ""} onChange={onDepends} />
          </FormRow>
          {task.depends_on.length > 0 && (
            <FormRow label="Run if dependencies" hint="Decides whether this task runs, based on how its upstream tasks ended.">
              <Select<RunIf> className="w-full max-w-[320px]" value={task.run_if} onChange={(run_if) => onChange({ ...task, run_if })}
                options={(Object.keys(RUN_IF_LABEL) as RunIf[]).map((r) => ({ value: r, label: RUN_IF_LABEL[r] }))} />
            </FormRow>
          )}
        </>
      )}
      {task.type !== "for_each" && (
        <FormRow label="Retries" hint={<>{task.retries == null && "Follows the default retry policy in the job's advanced settings. "}<LearnMore doc="jobs" anchor="retries" /></>}>
          <Segmented<"default" | "custom"> label="Retries" value={task.retries == null ? "default" : "custom"}
            options={[{ value: "default", label: "Job default" }, { value: "custom", label: "Custom" }]}
            onChange={(v) => onChange(v === "default" ? { ...task, retries: null, retry: null } : { ...task, ...fromPolicy(JOB_RETRY) })} />
          {task.retries != null && (
            <div className="mt-3 max-w-[560px]">
              <RetryPolicyEditor unit="retries" idPrefix="task-retry" showTimeoutToggle={supportsTimeout(task)} value={toPolicy(task.retries, task.retry)}
                onChange={(next) => onChange({ ...task, ...fromPolicy(next) })} />
            </div>
          )}
        </FormRow>
      )}
      {supportsTimeout(task) && (
        <FormRow label="Timeout" hint={`Seconds before the ${task.type === "for_each" ? "loop" : "task"} is stopped and counted as failed. Blank or 0 means no limit.`}>
          <Input type="number" min={0} max={86400} wrapperClassName="w-40" value={task.timeout_seconds || ""} placeholder="No timeout"
            onChange={(e) => onChange({ ...task, timeout_seconds: Math.max(0, Math.min(86400, Math.floor(Number(e.target.value) || 0))) })} />
        </FormRow>
      )}
      <FormRow label="Description">
        <Input wrapperClassName="w-full" value={task.description} onChange={(e) => onChange({ ...task, description: e.target.value })} />
      </FormRow>
    </div>
  );
}


