// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Plus, ShieldAlert, Trash2 } from "lucide-react";
import { Button, IconButton, Input, Select, type SelectOption } from "@/components/shell";
import type { NoiseRule } from "../types";
import { Section } from "../ui";
import { NumberField, Row, Switch, type SectionProps } from "./fields";

const METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"].map((m) => ({ value: m, label: m }));
const MODES: SelectOption<NoiseRule["mode"]>[] = [{ value: "skip", label: "Skip entirely" }, { value: "sample", label: "Keep a share" }];
const MAX_RULES = 50;

function RuleEditor({ rule, index, errors, ro, onChange, onRemove }: { rule: NoiseRule; index: number; errors: Record<string, string>; ro: boolean; onChange: (r: NoiseRule) => void; onRemove: () => void }) {
  const p = `activity.noise_rules.${index}`;
  const messages = [errors[`${p}.method`], errors[`${p}.route`], errors[`${p}.mode`], errors[`${p}.rate`], errors[p]].filter(Boolean);
  return (
    <li className="rounded-md border border-[var(--divider)] p-2.5">
      <div className="flex flex-wrap items-center gap-2">
        <Select aria-label={`Rule ${index + 1} method`} value={rule.method} onChange={(method) => onChange({ ...rule, method })} options={METHODS} disabled={ro} className="min-w-[110px]!" />
        <Input value={rule.route} onChange={(e) => onChange({ ...rule, route: e.target.value })} disabled={ro} aria-label={`Rule ${index + 1} route`} invalid={!!errors[`${p}.route`]} placeholder="/api/health" wrapperClassName="min-w-0 flex-1 basis-40" className="mono" />
        <Select aria-label={`Rule ${index + 1} mode`} value={rule.mode} onChange={(mode) => onChange(mode === "skip" ? { method: rule.method, route: rule.route, mode } : { ...rule, mode, rate: rule.rate ?? 0.1 })} options={MODES} disabled={ro} />
        {rule.mode === "sample" && (
          <Input type="number" min={0.001} max={1} step={0.01} value={rule.rate === undefined || Number.isNaN(rule.rate) ? "" : rule.rate} disabled={ro} aria-label={`Rule ${index + 1} share kept, 0 to 1`} invalid={!!errors[`${p}.rate`]}
            onChange={(e) => onChange({ ...rule, rate: e.target.value === "" ? Number.NaN : Number(e.target.value) })} wrapperClassName="w-24" className="tnum text-right" />
        )}
        <IconButton label={`Remove rule ${index + 1}`} icon={<Trash2 />} disabled={ro} onClick={onRemove} />
      </div>
      {messages.map((m) => <p key={m} role="alert" className="mt-1 text-[12px] text-[var(--err)]">{m}</p>)}
    </li>
  );
}

export function ActivitySection({ d, set, errors, ro }: SectionProps) {
  const a = d.activity;
  return (
    <Section title="Activity" note="The request log: who called what, how long it took, how it ended.">
      <Switch label="Request log" hint="Records every API request: method, route template, status, time taken and the person." checked={a.enabled} onChange={(v) => set((x) => { x.activity.enabled = v; })} disabled={ro} error={errors["activity.enabled"]} />
      <Switch label="Store raw IP addresses" hint="Off keeps only a salted hash, which still tells apart addresses without revealing them." checked={a.store_raw_ip} onChange={(v) => set((x) => { x.activity.store_raw_ip = v; })} disabled={ro} error={errors["activity.store_raw_ip"]} />
      {a.store_raw_ip && (
        <p role="note" className="my-2 flex items-start gap-2 rounded-md border border-[var(--accent-5-line)] bg-[var(--warn-bg)] px-3 py-2 text-[12px] text-[var(--warn)]">
          <ShieldAlert size={14} className="mt-0.5 shrink-0" aria-hidden />
          IP addresses are personal data. Keep this off unless you need them for an investigation, tell the people who use the workspace, and shorten the activity retention below.
        </p>
      )}
      <NumberField path="activity.validation_spike_per_minute" label="Validation error spike" hint="Requests rejected with 422 per minute above which they are grouped as one issue." value={a.validation_spike_per_minute} onChange={(v) => set((x) => { x.activity.validation_spike_per_minute = v; })} disabled={ro} error={errors["activity.validation_spike_per_minute"]} />
      <Row label="Noise rules" hint="Routes that are called constantly and add nothing, such as health checks. Skip drops them; keep a share records only that fraction." error={errors["activity.noise_rules"]}>
        <span className="text-[12px] text-[var(--muted)]">{a.noise_rules.length} of {MAX_RULES}</span>
      </Row>
      <ul className="mt-1 space-y-2">
        {a.noise_rules.length === 0 && <li className="text-[12px] text-[var(--muted)]">No rules: every request is recorded.</li>}
        {a.noise_rules.map((r, i) => (
          <RuleEditor key={i} rule={r} index={i} errors={errors} ro={ro}
            onChange={(next) => set((x) => { x.activity.noise_rules[i] = next; })} onRemove={() => set((x) => { x.activity.noise_rules.splice(i, 1); })} />
        ))}
      </ul>
      <Button className="mt-3" size="sm" icon={<Plus />} disabled={ro || a.noise_rules.length >= MAX_RULES}
        onClick={() => set((x) => { x.activity.noise_rules.push({ method: "GET", route: "/", mode: "skip" }); })}>Add rule</Button>
    </Section>
  );
}
