// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Field, Input, Select, TextArea, type SelectOption } from "@/components/shell";
import type { PolicyAction } from "../types";
import { usePolicyEnv } from "./env";
import { Labeled, MapEditor, TagInput } from "./FormBits";
import { NOTIFY_KINDS, PRIORITIES, ROUTE_TARGETS, paramList, paramMap, paramText, withParam } from "./model";

const cap = (s: string) => s[0].toUpperCase() + s.slice(1);
const PRIORITY_OPTIONS: SelectOption[] = [{ value: "", label: "Queue default" }, ...PRIORITIES.map((p) => ({ value: p, label: cap(p) }))];
const NOTIFY_OPTIONS: SelectOption[] = NOTIFY_KINDS.map((k) => ({ value: k, label: cap(k) }));
const ROUTE_OPTIONS: SelectOption[] = ROUTE_TARGETS.map((t) => ({ value: t, label: cap(t) }));
const TARGET_LABEL: Record<string, string> = { queue: "Queue", team: "Team name", user: "Username", agent: "Agent name" };

/** What the server says about the parameters of an action type (description, whether it is required), looked up by parameter name. */
function useParamSpec(a: PolicyAction) {
  const { catalog } = usePolicyEnv();
  const spec = catalog.data?.actions.find((x) => x.type === a.type);
  return (name: string) => {
    const p = spec?.params.find((x) => x.name === name);
    return { hint: p?.description, required: p?.required };
  };
}

/** A queue chosen from the project's queues; the id typed by hand when the list cannot be loaded. */
function QueuePicker({ label, value, onChange, allowDefault, required }: { label: string; value: string; onChange: (v: string) => void; allowDefault?: boolean; required?: boolean }) {
  const { queues, readOnly } = usePolicyEnv();
  if (queues.error) {
    return <Field label={label} required={required} hint={`The queues could not be loaded (${queues.error}). Type the queue id.`}><Input value={value} disabled={readOnly} onChange={(e) => onChange(e.target.value)} /></Field>;
  }
  const options: SelectOption[] = (queues.data ?? []).map((q) => ({ value: q.id, label: q.name, description: q.description || undefined }));
  if (allowDefault) options.unshift({ value: "", label: "Project default queue" });
  if (value && !options.some((o) => o.value === value)) options.push({ value, label: `${value} (not in this project)` });
  return (
    <Labeled label={required ? `${label} (required)` : label}>
      <Select aria-label={label} value={value} options={options} onChange={onChange} disabled={readOnly || queues.data === null}
        placeholder={queues.data === null ? "Loading queues" : (queues.data.length === 0 ? "No queues yet" : "Choose a queue")} />
    </Labeled>
  );
}

function JobPicker({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  const { jobs, readOnly } = usePolicyEnv();
  if (jobs.error) {
    return <Field label="Job id" required hint={`The jobs could not be loaded (${jobs.error}). Type the job id.`}><Input value={value} inputMode="numeric" disabled={readOnly} onChange={(e) => onChange(e.target.value)} /></Field>;
  }
  const options: SelectOption[] = (jobs.data ?? []).map((j) => ({ value: String(j.id), label: j.name, description: `Job ${j.id}` }));
  if (value && !options.some((o) => o.value === value)) options.push({ value, label: `Job ${value} (not found)` });
  return (
    <Labeled label="Job (required)">
      <Select aria-label="Job" value={value} options={options} onChange={onChange} disabled={readOnly || jobs.data === null}
        placeholder={jobs.data === null ? "Loading jobs" : (jobs.data.length === 0 ? "No jobs yet" : "Choose a job")} />
    </Labeled>
  );
}

function ActionFields({ action, onChange }: { action: PolicyAction; onChange: (next: PolicyAction) => void }) {
  const { readOnly } = usePolicyEnv();
  const spec = useParamSpec(action);
  const set = (key: string, value: unknown) => onChange(withParam(action, key, value));
  const text = (key: string) => paramText(action, key);
  const priority = (
    <Labeled label="Priority" hint={spec("priority").hint}>
      <Select aria-label="Priority" value={text("priority")} options={PRIORITY_OPTIONS} onChange={(v) => set("priority", v)} disabled={readOnly} />
    </Labeled>
  );
  const reason = (
    <Field label="Reason" required={spec("reason").required} hint={spec("reason").hint}>
      <Input value={text("reason")} disabled={readOnly} placeholder="Why this happens" onChange={(e) => set("reason", e.target.value)} />
    </Field>
  );

  switch (action.type) {
    case "route": {
      const to = text("to") || "queue";
      return (
        <div className="grid gap-3 sm:grid-cols-2">
          <Labeled label="Send to"><Select aria-label="Send to" value={to} options={ROUTE_OPTIONS} onChange={(v) => { const params: Record<string, unknown> = { ...action.params, to: v }; delete params.target; onChange({ ...action, params }); }} disabled={readOnly} /></Labeled>
          {to === "queue"
            ? <QueuePicker label="Queue" required value={text("target")} onChange={(v) => set("target", v)} />
            : <Field label={TARGET_LABEL[to]} required hint={spec("target").hint}><Input value={text("target")} disabled={readOnly} onChange={(e) => set("target", e.target.value)} /></Field>}
          {priority}
          {reason}
        </div>
      );
    }
    case "flag_review":
      return (
        <div className="grid gap-3 sm:grid-cols-2">
          <QueuePicker label="Queue" value={text("queue")} onChange={(v) => set("queue", v)} allowDefault />
          {priority}
          <Field label="Due within (hours)" hint={spec("sla_hours").hint}>
            <Input type="number" min={1} step={1} value={text("sla_hours")} disabled={readOnly} onChange={(e) => set("sla_hours", e.target.value === "" ? null : Math.trunc(Number(e.target.value)))} />
          </Field>
          {reason}
        </div>
      );
    case "reject":
      return <div className="grid gap-3">{reason}</div>;
    case "trigger_job":
      return (
        <div className="grid gap-3 sm:grid-cols-2">
          <JobPicker value={text("job_id")} onChange={(v) => set("job_id", v === "" || Number.isNaN(Number(v)) ? v : Number(v))} />
          <div className="sm:col-span-2">
            <MapEditor label="Job parameters" keyLabel="Parameter" valueLabel="Value" value={Object.fromEntries(paramMap(action, "parameters"))} disabled={readOnly}
              keyPlaceholder="Parameter name" valuePlaceholder="{{document_id}}" hint={spec("parameters").hint} onChange={(m) => set("parameters", m)} />
          </div>
        </div>
      );
    case "webhook":
      return (
        <Field label="Event" hint={spec("event").hint}>
          <Input value={text("event")} disabled={readOnly} placeholder="docintel.decision" onChange={(e) => set("event", e.target.value)} />
        </Field>
      );
    case "write_table":
      return (
        <div className="grid gap-3">
          <div className="grid gap-3 sm:grid-cols-3">
            <Field label="Catalog" required><Input value={text("catalog")} disabled={readOnly} spellCheck={false} onChange={(e) => set("catalog", e.target.value)} /></Field>
            <Field label="Schema" required><Input value={text("schema")} disabled={readOnly} spellCheck={false} onChange={(e) => set("schema", e.target.value)} /></Field>
            <Field label="Table" required><Input value={text("table")} disabled={readOnly} spellCheck={false} onChange={(e) => set("table", e.target.value)} /></Field>
          </div>
          <MapEditor label="Columns (at least one)" keyLabel="Column" valueLabel="Value" value={Object.fromEntries(paramMap(action, "columns"))} disabled={readOnly}
            keyPlaceholder="column_name" valuePlaceholder="{{fields.total}}" hint={spec("columns").hint} onChange={(m) => set("columns", m)} />
        </div>
      );
    case "notify":
      return (
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Title" required hint={spec("title").hint}><Input value={text("title")} disabled={readOnly} onChange={(e) => set("title", e.target.value)} /></Field>
          <Labeled label="Kind"><Select aria-label="Kind" value={text("kind") || "info"} options={NOTIFY_OPTIONS} onChange={(v) => set("kind", v)} disabled={readOnly} /></Labeled>
          <div className="sm:col-span-2"><Field label="Message" hint={spec("body").hint}><TextArea rows={2} value={text("body")} disabled={readOnly} onChange={(e) => set("body", e.target.value)} /></Field></div>
          <div className="sm:col-span-2"><TagInput label="Users" values={paramList(action, "users")} disabled={readOnly} placeholder="Type a username and press Enter" hint={spec("users").hint} onChange={(v) => set("users", v)} /></div>
        </div>
      );
    case "tag":
      return <TagInput label="Tags (at least one)" values={paramList(action, "tags")} disabled={readOnly} placeholder="needs-signature" hint={spec("tags").hint} onChange={(v) => set("tags", v)} />;
    case "auto_approve":
      return <p className="text-[var(--muted)]">Takes no settings. The result is accepted as it is.</p>;
  }
}

const TEXT_ACTIONS = ["route", "flag_review", "reject", "trigger_job", "write_table", "notify"];

/** The parameter form of one action; each type shows only the parameters it takes. Types with text parameters add the placeholder syntax once. */
export function ActionForm({ action, onChange }: { action: PolicyAction; onChange: (next: PolicyAction) => void }) {
  const { catalog } = usePolicyEnv();
  return (
    <div className="flex flex-col gap-2.5">
      <ActionFields action={action} onChange={onChange} />
      {TEXT_ACTIONS.includes(action.type) && catalog.data?.placeholders && <p className="text-[12px] text-[var(--muted)]">{catalog.data.placeholders}</p>}
    </div>
  );
}
