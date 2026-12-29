// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ChevronDown, ChevronRight, FlaskConical, Plus, X } from "lucide-react";
import { Fragment, useState } from "react";
import { api } from "@/app/lib";
import { cx, ErrorBanner, rowCls, Select, td, th } from "@/components/admin/ui";
import { Badge, Button, Field, IconButton, Input, toast } from "@/components/shell";
import type { EvalResult, Meta, PrincipalKind } from "./types";

type FieldKind = "text" | "number" | "size" | "type" | "components";
type FieldDef = { key: string; label: string; kind: FieldKind; placeholder?: string };

const NAME: FieldDef = { key: "name", label: "Name", kind: "text" };
const PROVIDER: FieldDef = { key: "provider", label: "Provider", kind: "text", placeholder: "aws" };
const REGION: FieldDef = { key: "region", label: "Region", kind: "text", placeholder: "us-east-1" };

/** Request attributes the test form offers for each resource type. `tags: true` adds key=value rows. */
const RESOURCES: Record<string, { fields: FieldDef[]; tags: boolean; defaults: Record<string, string> }> = {
  Warehouse: {
    fields: [
      NAME,
      { key: "size", label: "Size", kind: "size" },
      { key: "type", label: "Type", kind: "type" },
      { key: "min_clusters", label: "Min clusters", kind: "number" },
      { key: "max_clusters", label: "Max clusters", kind: "number" },
      { key: "auto_stop_minutes", label: "Auto stop (minutes, 0 = never)", kind: "number" },
    ],
    tags: true,
    defaults: { name: "test-warehouse", size: "Small", type: "Serverless", min_clusters: "1", max_clusters: "1", auto_stop_minutes: "10" },
  },
  Instance: {
    fields: [
      NAME, PROVIDER, REGION,
      { key: "instance_type", label: "Instance type", kind: "text", placeholder: "m5.large" },
      { key: "disk_gb", label: "Disk (GB)", kind: "number" },
      { key: "est_cost_per_hour", label: "Estimated cost per hour (USD)", kind: "number" },
    ],
    tags: true,
    defaults: { name: "test-instance", provider: "aws", region: "us-east-1", instance_type: "m5.large", disk_gb: "100", est_cost_per_hour: "0.2" },
  },
  CloudAccount: { fields: [PROVIDER, NAME], tags: false, defaults: { provider: "aws", name: "test-account" } },
  Engine: {
    fields: [NAME, { key: "host", label: "Host", kind: "text" }, PROVIDER, REGION, { key: "components", label: "Components", kind: "components" }],
    tags: false,
    defaults: { name: "test-engine" },
  },
  Job: {
    fields: [
      { key: "host", label: "Host", kind: "text" },
      { key: "task_type", label: "Task type", kind: "text", placeholder: "notebook" },
      { key: "engine", label: "Engine", kind: "text" },
      PROVIDER, REGION,
    ],
    tags: false,
    defaults: { task_type: "notebook" },
  },
};
const WAREHOUSE_TYPES = ["Serverless", "Pro", "Classic"];

type Form = { values: Record<string, string>; tags: { key: string; value: string }[] };
const blank = (resource: string): Form => ({ values: { ...RESOURCES[resource].defaults }, tags: [] });

function Trace({ rows }: { rows: EvalResult["trace"] }) {
  const [open, setOpen] = useState<Set<string>>(new Set());
  const toggle = (k: string) => setOpen((s) => { const n = new Set(s); if (n.has(k)) n.delete(k); else n.add(k); return n; });
  if (rows.length === 0) return <p className="text-[var(--muted)]">No statements were evaluated.</p>;
  return (
    <table className="w-full table-fixed">
      <thead>
        <tr>
          <th className={th} style={{ width: 32 }}><span className="sr-only">Show statement</span></th>
          <th className={th}>Policy</th><th className={th}>Rule</th>
          <th className={th} style={{ width: 80 }}>Effect</th><th className={th} style={{ width: 100 }}>Matched</th>
          <th className={th} style={{ width: 130 }}>Assignment</th><th className={th}>Error</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((r, i) => {
          const k = `${r.policy_id}:${r.rule}:${i}`;
          const isOpen = open.has(k);
          const Chevron = isOpen ? ChevronDown : ChevronRight;
          return (
            <Fragment key={k}>
              <tr className={rowCls}>
                <td className={td}>
                  <IconButton size="sm" label={isOpen ? `Hide statement of ${r.rule}` : `Show statement of ${r.rule}`} icon={<Chevron />} aria-expanded={isOpen} tooltip={false} onClick={() => toggle(k)} />
                </td>
                <td className={cx(td, "truncate")} title={r.policy}>{r.policy}</td>
                <td className={cx(td, "truncate")} title={r.rule}>{r.rule}</td>
                <td className={td}><Badge tone={r.effect === "forbid" ? "err" : "ok"}>{r.effect}</Badge></td>
                <td className={td}>{r.assigned ? <Badge tone={r.matched ? "warn" : "neutral"}>{r.matched ? "Matched" : "No match"}</Badge> : <span className="text-[var(--muted)]">-</span>}</td>
                <td className={td}>{r.assigned ? <Badge tone="info">Assigned</Badge> : <Badge>Skipped</Badge>}</td>
                <td className={cx(td, "break-words text-[var(--err)]")}>{r.error}</td>
              </tr>
              {isOpen && (
                <tr className={rowCls}>
                  <td />
                  <td className="px-2 pb-3" colSpan={6}>
                    {!r.assigned && <p className="mb-1 text-[12px] text-[var(--muted)]">Skipped because the policy is assigned to other principals.</p>}
                    <pre className="overflow-auto rounded-lg border border-[var(--line)] bg-[var(--bg)] p-3 font-mono text-[12px] leading-5">{r.text}</pre>
                  </td>
                </tr>
              )}
            </Fragment>
          );
        })}
      </tbody>
    </table>
  );
}

/**
 * Test policy. With `getDraft` the unsaved Cedar it returns replaces the stored policy `policyId` (or is added when there is none);
 * without it the currently enabled stored policies are tested as they are.
 */
export default function TestPanel({ meta, getDraft, policyId, intro }: { meta: Meta; getDraft?: () => Promise<string>; policyId?: string; intro?: string }) {
  const principals = [
    ...meta.principals.users.map((p) => ({ kind: "user" as PrincipalKind, id: p.id, label: `${p.name === p.username ? p.name : `${p.name} (${p.username})`}, user` })),
    ...meta.principals.groups.map((p) => ({ kind: "group" as PrincipalKind, id: p.id, label: `${p.name}, group` })),
    ...meta.principals.roles.map((p) => ({ kind: "role" as PrincipalKind, id: p.id, label: `${p.name}, role` })),
  ].map((p) => ({ ...p, value: `${p.kind}:${p.id}` }));

  const [principal, setPrincipal] = useState(principals[0]?.value ?? "");
  const [action, setAction] = useState(meta.actions[0]?.id ?? "");
  const [forms, setForms] = useState<Record<string, Form>>({});
  const [components, setComponents] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<EvalResult | null>(null);

  const resource = meta.actions.find((a) => a.id === action)?.resource ?? "Warehouse";
  const def = RESOURCES[resource];
  const form = forms[resource] ?? blank(resource);
  const patch = (next: Partial<Form>) => setForms({ ...forms, [resource]: { ...form, ...next } });
  const setValue = (key: string, v: string) => patch({ values: { ...form.values, [key]: v } });

  async function run() {
    const chosen = principals.find((p) => p.value === principal);
    if (!chosen) { toast.error("Choose who the request is made by."); return; }
    const attributes: Record<string, unknown> = {};
    for (const f of def.fields) {
      if (f.kind === "components") {
        attributes.components = components.split(",").map((s) => s.trim()).filter(Boolean);
        continue;
      }
      const v = (form.values[f.key] ?? "").trim();
      if (!v) continue;
      attributes[f.key] = f.kind === "number" ? Number(v) : v;
    }
    if (def.tags) attributes.tags = Object.fromEntries(form.tags.filter((t) => t.key.trim()).map((t) => [t.key.trim(), t.value]));
    setBusy(true);
    setResult(null);
    try {
      const body: Record<string, unknown> = { principal: { kind: chosen.kind, id: chosen.id }, action, attributes };
      if (getDraft) {
        body.draft = { cedar: await getDraft() };
        if (policyId) body.policy_id = policyId;
      }
      setResult(await api<EvalResult>("/api/policies/compute/evaluate", { method: "POST", body: JSON.stringify(body) }));
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      <p className="mb-3 text-[12px] text-[var(--muted)]">
        {intro ?? (getDraft ? "Runs the edits on this page, saved or not, together with the other enabled policies." : "Runs the enabled policies as they are saved.")}
        {" "}Choose who makes the request and what it asks for.
      </p>
      <div className="grid grid-cols-2 gap-4">
        <Field label="Principal">
          <Select label="Principal" className="w-full" value={principal} onChange={setPrincipal} options={principals.map((p) => ({ value: p.value, label: p.label }))} />
        </Field>
        <Field label="Action">
          <Select label="Action" className="w-full" value={action} onChange={(a) => { setAction(a); setResult(null); }} options={meta.actions.map((a) => ({ value: a.id, label: `${a.label} (${a.id})` }))} />
        </Field>
      </div>
      <fieldset className="mt-4 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4">
        <legend className="px-1.5 font-semibold">Request attributes ({resource})</legend>
        <div className="grid grid-cols-2 gap-3">
          {def.fields.map((f) => (
            <Field key={`${resource}.${f.key}`} label={f.label}>
              {f.kind === "size" ? (
                <Select label={f.label} className="w-full" value={form.values[f.key] ?? ""} onChange={(v) => setValue(f.key, v)}
                  options={[{ value: "", label: "Not set" }, ...meta.sizes.map((s) => ({ value: s.name, label: s.name }))]} />
              ) : f.kind === "type" ? (
                <Select label={f.label} className="w-full" value={form.values[f.key] ?? ""} onChange={(v) => setValue(f.key, v)}
                  options={[{ value: "", label: "Not set" }, ...WAREHOUSE_TYPES.map((t) => ({ value: t, label: t }))]} />
              ) : f.kind === "components" ? (
                <Input wrapperClassName="w-full" value={components} placeholder="Comma separated, for example jupyter, spark" onChange={(e) => setComponents(e.target.value)} />
              ) : (
                <Input wrapperClassName="w-full" type={f.kind === "number" ? "number" : "text"} min={f.kind === "number" ? 0 : undefined} step={f.key === "est_cost_per_hour" ? "any" : undefined}
                  value={form.values[f.key] ?? ""} placeholder={f.placeholder} onChange={(e) => setValue(f.key, e.target.value)} />
              )}
            </Field>
          ))}
        </div>
        {def.tags && (
          <div className="mt-3">
            <div className="mb-1 font-semibold">Tags</div>
            <div className="grid gap-2">
              {form.tags.map((t, i) => (
                <div key={i} className="flex items-center gap-2">
                  <Input wrapperClassName="min-w-0 flex-1" aria-label={`Tag ${i + 1} key`} placeholder="key" value={t.key}
                    onChange={(e) => patch({ tags: form.tags.map((x, j) => (j === i ? { ...x, key: e.target.value } : x)) })} />
                  <span aria-hidden>=</span>
                  <Input wrapperClassName="min-w-0 flex-1" aria-label={`Tag ${i + 1} value`} placeholder="value" value={t.value}
                    onChange={(e) => patch({ tags: form.tags.map((x, j) => (j === i ? { ...x, value: e.target.value } : x)) })} />
                  <IconButton label={`Remove tag ${i + 1}`} icon={<X />} onClick={() => patch({ tags: form.tags.filter((_, j) => j !== i) })} />
                </div>
              ))}
              <div><Button size="sm" icon={<Plus />} onClick={() => patch({ tags: [...form.tags, { key: "", value: "" }] })}>Add tag</Button></div>
            </div>
          </div>
        )}
      </fieldset>
      <div className="mt-4 flex items-center gap-3">
        <Button variant="primary" icon={<FlaskConical />} loading={busy} disabled={!principal || !action} onClick={() => void run()}>Run test</Button>
      </div>
      {result && (
        <div className="mt-5 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4" aria-live="polite">
          <div className="flex flex-wrap items-center gap-3">
            <Badge tone={result.allowed ? "ok" : "err"} dot className="h-6 px-3 text-[13px] font-semibold">{result.allowed ? "Allowed" : "Denied"}</Badge>
            <span className="text-[12px] text-[var(--muted)]">
              as {result.principal.username}
              {result.principal.groups.length > 0 && `, groups: ${result.principal.groups.join(", ")}`}
              {result.principal.roles.length > 0 && `, roles: ${result.principal.roles.join(", ")}`}
              {result.principal.admin && ", admin"}
            </span>
          </div>
          {result.message && <p className="mt-2">{result.message}</p>}
          {result.errors.length > 0 && (
            <div className="mt-3"><ErrorBanner><ul className="list-disc pl-4">{result.errors.map((e, i) => <li key={i}>{e}</li>)}</ul></ErrorBanner></div>
          )}
          <h3 className="mb-1 mt-4 font-semibold">Statements evaluated</h3>
          <Trace rows={result.trace} />
        </div>
      )}
    </div>
  );
}
