// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ActionType, Facts, FieldSpec, LabelSpec, PolicyAction, PolicyRule, Priority } from "../types";

export const PRIORITIES: Priority[] = ["low", "normal", "high", "urgent"];
/** The actions a model may choose (the server accepts no others). */
export const LLM_ACTIONS: ActionType[] = ["flag_review", "route", "auto_approve", "reject"];
export const NOTIFY_KINDS = ["info", "warning", "failure", "success"] as const;
export const ROUTE_TARGETS = ["queue", "team", "user", "agent"] as const;

/** What each action does, in the words the editor uses. The parameters live in ActionForm. */
export const ACTION_META: Record<ActionType, { label: string; description: string }> = {
  route: { label: "Route", description: "Send the document to a queue, a team, a person or an agent." },
  auto_approve: { label: "Auto-approve", description: "Accept the result as it is, without a person looking at it." },
  flag_review: { label: "Flag for review", description: "Create a review item so a person checks the result." },
  reject: { label: "Reject", description: "Refuse the document and record the reason." },
  trigger_job: { label: "Trigger job", description: "Start a job and pass it the document." },
  webhook: { label: "Send webhook", description: "Deliver the decision to the webhook subscriptions of an event." },
  write_table: { label: "Write to table", description: "Append one row to a governed table." },
  notify: { label: "Notify", description: "Send a notification to people." },
  tag: { label: "Tag", description: "Add tags to the document." },
};

/** The action a new entry of a type starts as: the parameters with a sensible default are filled, the rest is left out. */
export function newAction(type: ActionType): PolicyAction {
  switch (type) {
    case "route": return { type, params: { to: "queue" } };
    case "webhook": return { type, params: { event: "docintel.decision" } };
    case "notify": return { type, params: { kind: "info" } };
    case "trigger_job": return { type, params: { parameters: { document_id: "{{document_id}}" } } };
    case "write_table": return { type, params: { columns: {} } };
    case "tag": return { type, params: { tags: [] } };
    default: return { type, params: {} };
  }
}

const isBlank = (v: unknown) => v === "" || v === null || v === undefined || (Array.isArray(v) && v.length === 0);

/** One parameter set or, when blank, removed: keeps the stored JSON free of empty keys. */
export function withParam(a: PolicyAction, key: string, value: unknown): PolicyAction {
  const params = { ...a.params };
  if (isBlank(value)) delete params[key];
  else params[key] = value;
  return { ...a, params };
}

export const paramText = (a: PolicyAction, key: string): string => {
  const v = a.params[key];
  return typeof v === "string" ? v : v === undefined || v === null ? "" : String(v);
};
export const paramList = (a: PolicyAction, key: string): string[] => {
  const v = a.params[key];
  return Array.isArray(v) ? v.map(String) : [];
};
export const paramMap = (a: PolicyAction, key: string): [string, string][] => {
  const v = a.params[key];
  return v && typeof v === "object" && !Array.isArray(v) ? Object.entries(v as Record<string, unknown>).map(([k, x]) => [k, typeof x === "string" ? x : JSON.stringify(x)]) : [];
};

/** One short phrase for an action ("route to queue ap-review", "tag urgent"), for the one line summary of a rule. */
export function describeAction(a: PolicyAction, queueName: (id: string) => string = (id) => id): string {
  const text = (k: string) => paramText(a, k);
  switch (a.type) {
    case "route": return `route to ${text("to") || "queue"}${text("target") ? ` ${text("to") === "queue" || !text("to") ? queueName(text("target")) : text("target")}` : ""}`;
    case "auto_approve": return "auto-approve";
    case "flag_review": return `flag for review${text("queue") ? ` in ${queueName(text("queue"))}` : ""}`;
    case "reject": return "reject";
    case "trigger_job": return `trigger job ${text("job_id") || "(none chosen)"}`;
    case "webhook": return `send webhook ${text("event") || "docintel.decision"}`;
    case "write_table": return `write a row to ${[text("catalog"), text("schema"), text("table")].filter(Boolean).join(".") || "a table"}`;
    case "notify": return `notify${paramList(a, "users").length ? ` ${paramList(a, "users").join(", ")}` : ""}`;
    case "tag": return `tag ${paramList(a, "tags").join(", ") || "(no tags)"}`;
  }
}

export function describeActions(actions: PolicyAction[], queueName?: (id: string) => string): string {
  return actions.length ? actions.map((a) => describeAction(a, queueName)).join(", then ") : "do nothing";
}

const ID_OK = /^[A-Za-z0-9_.-]{1,64}$/;
export const isValidRuleId = (id: string) => ID_OK.test(id);

/** `base`, or `base-2`, `base-3` ... the first one no rule uses. */
export function uniqueRuleId(rules: PolicyRule[], base: string): string {
  const stem = base.replace(/[^A-Za-z0-9_.-]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 56) || "rule";
  const taken = new Set(rules.map((r) => r.id));
  if (!taken.has(stem)) return stem;
  for (let n = 2; ; n += 1) if (!taken.has(`${stem}-${n}`)) return `${stem}-${n}`;
}

let keySeq = 0;
/** A client side identity for a card, so reordering and renaming a rule never remounts its editor. */
export const nextKey = (prefix = "k") => `${prefix}${++keySeq}`;

// ---------------------------------------------------------------- hints from the project's schema and taxonomy

export type FieldHint = { name: string; type: string; required: boolean };

/** Every field of a schema; nested object fields appear as `parent.child`. */
export function flattenFields(fields: FieldSpec[], prefix = ""): FieldHint[] {
  return fields.flatMap((f) => {
    const name = prefix ? `${prefix}.${f.name}` : f.name;
    return [{ name, type: f.type, required: f.required }, ...flattenFields(f.fields ?? [], name)];
  });
}

/** Every label of a taxonomy as the full path a classification reports ("finance/invoice"). */
export function flattenLabels(labels: LabelSpec[], prefix = ""): string[] {
  return labels.flatMap((l) => {
    const path = prefix ? `${prefix}/${l.name}` : l.name;
    return [path, ...flattenLabels(l.children ?? [], path)];
  });
}

const SAMPLE_BY_TYPE: Record<string, unknown> = { string: "sample text", number: 120.5, integer: 3, boolean: true, date: "2026-01-31", enum: "", currency: 1250, array: [], object: {} };

/** A complete Facts object for the Simulate tab, shaped by the project's schema and taxonomy so the expressions of the policy find their variables. */
export function factsTemplate(fields: FieldHint[], labels: string[]): Facts {
  const label = labels[0] ?? "invoice";
  const top = fields.filter((f) => !f.name.includes("."));
  return {
    filename: "sample.pdf", pages: 2, language: "en", label, labels: [label], label_confidence: 0.92, scores: { [label]: 0.92 },
    fields: Object.fromEntries(top.map((f) => [f.name, SAMPLE_BY_TYPE[f.type] ?? ""])),
    field_confidence: Object.fromEntries(top.map((f) => [f.name, 0.9])),
    field_status: Object.fromEntries(top.map((f) => [f.name, "found"])),
    missing: [], confidence: 0.9, needs_review: false, pii: [], pii_count: 0, extra: {},
  };
}

/** A copy of `list` with the item at `from` moved to `to`. */
export function moveItem<T>(list: T[], from: number, to: number): T[] {
  const next = list.slice();
  const [item] = next.splice(from, 1);
  next.splice(to, 0, item);
  return next;
}
