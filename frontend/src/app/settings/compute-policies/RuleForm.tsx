// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Ban, Plus, Trash2, X } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { Check, Select } from "@/components/admin/ui";
import { Badge, Button, EmptyState, Field, IconButton, IconTile, Input, Menu, toast } from "@/components/shell";
import { SCOPE_LABEL, type FormRule, type Meta, type ScopeKind } from "./types";

/** A rule as the builder edits it. `uid` only keys the list. */
export type UiRule = {
  uid: number;
  kind: string;
  scope: ScopeKind;
  /** Group or role name, or the user's username. */
  name: string;
  values: string[];
  actions: string[];
  message: string;
};

type ValueInput = "size" | "sizes" | "list" | "minutes" | "cost";
const KIND_UI: Record<string, { input: ValueInput; label: string; placeholder?: string; hint?: string }> = {
  max_size: { input: "size", label: "Largest allowed size", hint: "Anything bigger is blocked." },
  allowed_sizes: { input: "sizes", label: "Allowed sizes", hint: "Any size not ticked is blocked." },
  allowed_instance_types: { input: "list", label: "Allowed instance types", placeholder: "m5.large", hint: "Any other instance type is blocked." },
  allowed_regions: { input: "list", label: "Allowed regions", placeholder: "us-east-1", hint: "Any other region is blocked." },
  max_auto_stop: { input: "minutes", label: "Longest auto stop (minutes)", hint: "Blocks longer auto stop times and warehouses that never stop." },
  max_cost: { input: "cost", label: "Highest estimated cost per hour (USD)", hint: "Blocks anything estimated above this." },
  required_tags: { input: "list", label: "Required tag keys", placeholder: "team", hint: "Blocks requests that are missing any of these tag keys." },
  forbid_providers: { input: "list", label: "Forbidden cloud providers", placeholder: "aws", hint: "Provider ids such as aws, azure or gcp." },
};

let seq = 0;

const defaultActions = (meta: Meta, kind: string) => meta.rule_kinds.find((k) => k.id === kind)?.actions ?? [];

function newRule(meta: Meta, kind: string): UiRule {
  return { uid: ++seq, kind, scope: "everyone", name: "", values: [], actions: [...defaultActions(meta, kind)], message: "" };
}

export function fromForm(rule: FormRule, meta: Meta): UiRule {
  const scope = (["group", "role", "user"] as const).find((s) => s === rule.principal?.kind) ?? "everyone";
  return {
    uid: ++seq,
    kind: rule.kind,
    scope,
    name: scope === "everyone" ? "" : rule.principal?.name ?? "",
    values: (rule.values ?? []).map(String),
    actions: rule.actions?.length ? [...rule.actions] : [...defaultActions(meta, rule.kind)],
    message: rule.message ?? "",
  };
}

/** The wire shape. Actions are only sent when they were narrowed, so the server keeps tracking the rule type's defaults. */
export function toForm(rule: UiRule, meta: Meta): FormRule {
  const defaults = defaultActions(meta, rule.kind);
  const narrowed = rule.actions.length !== defaults.length || rule.actions.some((a) => !defaults.includes(a));
  const out: FormRule = {
    kind: rule.kind,
    principal: rule.scope === "everyone" ? { kind: "everyone" } : { kind: rule.scope, name: rule.name },
    values: rule.values,
  };
  if (narrowed) out.actions = rule.actions;
  if (rule.message.trim()) out.message = rule.message.trim();
  return out;
}

function ruleProblem(rule: UiRule): string | null {
  if (rule.scope !== "everyone" && !rule.name) return `Choose which ${rule.scope} the rule applies to.`;
  if (rule.actions.length === 0) return "Choose at least one action.";
  const input = KIND_UI[rule.kind]?.input;
  const first = rule.values[0] ?? "";
  if (input === "size" && !first) return "Choose the largest allowed size.";
  if (input === "sizes" && rule.values.length === 0) return "Choose at least one size.";
  if (input === "list" && rule.values.length === 0) return "Add at least one value.";
  if (input === "minutes" && !/^\d+$/.test(first.trim())) return "Enter a whole number of minutes, 1 or more.";
  if (input === "minutes" && Number(first) < 1) return "Enter a whole number of minutes, 1 or more.";
  if (input === "cost" && !(Number(first) > 0)) return "Enter a cost above 0.";
  return null;
}

/** First problem across all rules, worded with the rule number, or null. */
export function rulesProblem(rules: UiRule[]): string | null {
  if (rules.length === 0) return "Add at least one rule.";
  for (let i = 0; i < rules.length; i++) {
    const p = ruleProblem(rules[i]);
    if (p) return `Rule ${i + 1}: ${p}`;
  }
  return null;
}

export function buildCedar(rules: UiRule[], meta: Meta): Promise<{ cedar: string }> {
  return api<{ cedar: string }>("/api/policies/compute/build", { method: "POST", body: JSON.stringify({ rules: rules.map((r) => toForm(r, meta)) }) });
}

/** Free-form list of strings: type a value and press Enter or comma. */
function ChipInput({ values, onChange, label, placeholder }: { values: string[]; onChange: (v: string[]) => void; label: string; placeholder?: string }) {
  const [draft, setDraft] = useState("");
  const commit = () => {
    const parts = draft.split(",").map((s) => s.trim()).filter(Boolean);
    if (parts.length) onChange([...values, ...parts.filter((p, i) => !values.includes(p) && parts.indexOf(p) === i)]);
    setDraft("");
  };
  return (
    <div>
      {values.length > 0 && (
        <ul className="mb-2 flex flex-wrap gap-1.5" aria-label={label}>
          {values.map((v) => (
            <li key={v}>
              <Badge tone="info" className="gap-1.5 pr-1">
                {v}
                <button type="button" aria-label={`Remove ${v}`} onClick={() => onChange(values.filter((x) => x !== v))} className="flex cursor-pointer rounded hover:text-[var(--err)]"><X size={12} /></button>
              </Badge>
            </li>
          ))}
        </ul>
      )}
      <div className="flex gap-2">
        <Input wrapperClassName="min-w-0 flex-1" aria-label={label} placeholder={placeholder ? `${placeholder}, then press Enter` : "Type a value, then press Enter"} value={draft}
          onChange={(e) => setDraft(e.target.value)} onBlur={commit}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === ",") { e.preventDefault(); commit(); }
            else if (e.key === "Backspace" && !draft && values.length) onChange(values.slice(0, -1));
          }} />
        <Button onClick={commit} disabled={!draft.trim()}>Add</Button>
      </div>
    </div>
  );
}

function ScopePicker({ meta, rule, onChange }: { meta: Meta; rule: UiRule; onChange: (patch: Partial<UiRule>) => void }) {
  const items = rule.scope === "group" ? meta.principals.groups.map((g) => ({ value: g.name, label: g.name }))
    : rule.scope === "role" ? meta.principals.roles.map((r) => ({ value: r.name, label: r.name }))
    : rule.scope === "user" ? meta.principals.users.map((u) => ({ value: u.username ?? u.name, label: u.name === u.username ? u.name : `${u.name} (${u.username})` }))
    : [];
  const options = [{ value: "", label: `Choose a ${rule.scope}` }, ...items];
  if (rule.name && !items.some((i) => i.value === rule.name)) options.push({ value: rule.name, label: `${rule.name} (no longer exists)` });
  return (
    <div className="flex flex-wrap gap-2">
      <Select label="Applies to" className="w-40" value={rule.scope}
        onChange={(v) => onChange({ scope: v as ScopeKind, name: "" })}
        options={(Object.keys(SCOPE_LABEL) as ScopeKind[]).map((s) => ({ value: s, label: SCOPE_LABEL[s] }))} />
      {rule.scope !== "everyone" && (
        <Select label={`Which ${rule.scope}`} className="w-64" value={rule.name} onChange={(v) => onChange({ name: v })} options={options} />
      )}
    </div>
  );
}

function RuleCard({ meta, rule, index, onChange, onRemove }: { meta: Meta; rule: UiRule; index: number; onChange: (patch: Partial<UiRule>) => void; onRemove: () => void }) {
  const ui = KIND_UI[rule.kind];
  const label = meta.rule_kinds.find((k) => k.id === rule.kind)?.label ?? rule.kind;
  const problem = ruleProblem(rule);
  const first = rule.values[0] ?? "";
  const kindActions = defaultActions(meta, rule.kind);
  return (
    <section aria-label={`Rule ${index + 1}: ${label}`} className="rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4">
      <div className="flex flex-wrap items-center gap-3">
        <IconTile icon={<Ban />} hue="rose" size="sm" />
        <span className="font-semibold">Rule {index + 1}</span>
        <Select label={`Rule ${index + 1} type`} className="w-72" value={rule.kind}
          onChange={(k) => onChange({ kind: k, values: [], actions: [...defaultActions(meta, k)] })}
          options={meta.rule_kinds.map((k) => ({ value: k.id, label: k.label }))} />
        <Badge tone="err" dot>forbid</Badge>
        <IconButton className="ml-auto" label={`Remove rule ${index + 1}`} icon={<Trash2 />} onClick={onRemove} />
      </div>
      <div className="mt-3 space-y-4">
        <div>
          <div className="mb-1 text-[13px] font-semibold">Applies to</div>
          <ScopePicker meta={meta} rule={rule} onChange={onChange} />
        </div>
        <div>
          <div className="mb-1 text-[13px] font-semibold" id={`rule-${rule.uid}-values`}>{ui?.label ?? "Values"}</div>
          {ui?.input === "size" && (
            <Select label={ui.label} className="w-48" value={first} onChange={(v) => onChange({ values: v ? [v] : [] })}
              options={[{ value: "", label: "Choose a size" }, ...meta.sizes.map((s) => ({ value: s.name, label: s.name }))]} />
          )}
          {ui?.input === "sizes" && (
            <div className="flex flex-wrap gap-x-5 gap-y-2" role="group" aria-labelledby={`rule-${rule.uid}-values`}>
              {meta.sizes.map((s) => (
                <Check key={s.name} checked={rule.values.includes(s.name)}
                  onChange={(on) => onChange({ values: on ? [...rule.values, s.name] : rule.values.filter((v) => v !== s.name) })}>{s.name}</Check>
              ))}
            </div>
          )}
          {ui?.input === "list" && <ChipInput label={ui.label} placeholder={ui.placeholder} values={rule.values} onChange={(v) => onChange({ values: v })} />}
          {ui?.input === "minutes" && (
            <Input type="number" min={1} step={1} wrapperClassName="w-40" aria-label={ui.label} value={first} onChange={(e) => onChange({ values: [e.target.value] })} />
          )}
          {ui?.input === "cost" && (
            <Input type="number" min={0} step={0.05} wrapperClassName="w-40" aria-label={ui.label} value={first} onChange={(e) => onChange({ values: [e.target.value] })} />
          )}
          {ui?.hint && <div className="mt-1 text-xs text-[var(--muted)]">{ui.hint}{ui.input === "cost" ? ` Warehouse cost is estimated at ${meta.usd_per_dbu_hour} USD per DBU hour.` : ""}</div>}
        </div>
        <div>
          <div className="mb-1 text-[13px] font-semibold" id={`rule-${rule.uid}-actions`}>Blocks these actions</div>
          <div className="flex flex-wrap gap-x-5 gap-y-2" role="group" aria-labelledby={`rule-${rule.uid}-actions`}>
            {kindActions.map((a) => (
              <Check key={a} checked={rule.actions.includes(a)}
                onChange={(on) => onChange({ actions: kindActions.filter((x) => (x === a ? on : rule.actions.includes(x))) })}>
                {meta.actions.find((m) => m.id === a)?.label ?? a}
              </Check>
            ))}
          </div>
        </div>
        <Field label="Message (optional)">
          <Input wrapperClassName="w-full" value={rule.message} placeholder="Shown to the user when this rule blocks a request. A default message is used when empty."
            onChange={(e) => onChange({ message: e.target.value })} />
        </Field>
        {problem && <div className="text-[12px] text-[var(--warn)]">{problem}</div>}
      </div>
    </section>
  );
}

/** The form builder: a list of forbid rules plus the generated Cedar preview. */
export default function RuleBuilder({ meta, rules, onChange }: { meta: Meta; rules: UiRule[]; onChange: (rules: UiRule[]) => void }) {
  const [preview, setPreview] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const update = (next: UiRule[]) => { setPreview(null); onChange(next); };

  async function showPreview() {
    const problem = rulesProblem(rules);
    if (problem) { toast.error(problem); setPreview(null); return; }
    setBusy(true);
    try { setPreview((await buildCedar(rules, meta)).cedar); }
    catch (e) { toast.error(e); setPreview(null); }
    finally { setBusy(false); }
  }

  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <Menu align="start" trigger={<Button variant="primary" icon={<Plus />}>Add rule</Button>}
          items={[{ type: "label", label: "Rule type" }, ...meta.rule_kinds.map((k) => ({ label: k.label, onSelect: () => update([...rules, newRule(meta, k.id)]) }))]} />
        <Button onClick={() => void showPreview()} loading={busy} disabled={rules.length === 0}>Preview Cedar</Button>
        <span className="text-[12px] text-[var(--muted)]">Each rule becomes one Cedar forbid statement.</span>
      </div>
      {rules.length === 0 ? (
        <EmptyState compact art="list" title="No rules yet" className="rounded-xl border border-dashed border-[var(--control-border)]"
          description="Use Add rule to block something, for example warehouses above a size or instances outside an approved region." />
      ) : (
        <div className="space-y-3">
          {rules.map((r, i) => (
            <RuleCard key={r.uid} meta={meta} rule={r} index={i}
              onChange={(patch) => update(rules.map((x) => (x.uid === r.uid ? { ...x, ...patch } : x)))}
              onRemove={() => update(rules.filter((x) => x.uid !== r.uid))} />
          ))}
        </div>
      )}
      {preview !== null && (
        <div className="mt-4">
          <div className="mb-1 flex items-center">
            <span className="text-[13px] font-semibold">Generated Cedar</span>
            <Button variant="ghost" size="sm" className="ml-auto" onClick={() => setPreview(null)}>Hide</Button>
          </div>
          <pre aria-label="Generated Cedar" className="max-h-80 overflow-auto rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3 font-mono text-[12px] leading-5">{preview}</pre>
        </div>
      )}
    </div>
  );
}
