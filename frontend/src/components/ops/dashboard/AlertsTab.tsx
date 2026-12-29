// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { BellRing, Plus, Trash2 } from "lucide-react";
import { useRef, useState } from "react";
import { api, ApiError } from "@/app/lib";
import { Toggle } from "@/components/admin/ui";
import { Badge, Button, EmptyState, IconButton, IconTile, Input, Select, Table, toast, type Column } from "@/components/shell";
import type { HealthRules, Rule } from "./types";
import { Card, NO_DATA, fmtWhen } from "./ui";
import { usePolling } from "./usePolling";

const shortUnit = (unit: string | undefined) => (unit ?? "").split(" (")[0];
const NEW_RULE: Rule = { id: null, name: "New rule", metric: "p95_ms", operator: ">", threshold: 0, for_seconds: 60, enabled: false, repeat_minutes: 60, owner: null };

/** A number field that keeps the typed text while the value is empty (NaN). */
function NumberInput({ value, onChange, unit, label, disabled }: { value: number; onChange: (v: number) => void; unit?: string; label: string; disabled: boolean }) {
  return (
    <Input type="number" aria-label={label} step="any" min={0} disabled={disabled} wrapperClassName="w-full min-w-0" value={Number.isFinite(value) ? value : ""}
      invalid={!Number.isFinite(value)} onChange={(e) => onChange(e.target.valueAsNumber)} trailing={unit ? <span className="text-[12px]">{unit}</span> : undefined} />
  );
}

/** `access` is undefined while the permissions are still loading: the controls stay off and no read-only note is shown yet. */
export function AlertsTab({ access }: { access: boolean | undefined }) {
  const canEdit = access === true;
  const rulesRead = usePolling<HealthRules>("/api/ops/health-rules", 10000);
  const [draft, setDraft] = useState<Rule[] | null>(null);
  const [saving, setSaving] = useState(false);
  const inFlight = useRef(false); // a second click lands before the button re-renders as disabled
  const [problem, setProblem] = useState<string | null>(null);
  const info = rulesRead.data;
  const rules = draft ?? info?.rules ?? [];

  if (!info) {
    return rulesRead.error
      ? <EmptyState compact title="Could not load the rules" description={rulesRead.error.message} action={<Button onClick={rulesRead.refresh}>Try again</Button>} />
      : <Card title="Health rules" icon={<BellRing />} hue="amber" loading><span /></Card>;
  }

  const edit = (i: number, patch: Partial<Rule>) => setDraft(rules.map((r, k) => (k === i ? { ...r, ...patch } : r)));
  const save = async () => {
    if (rules.some((r) => !r.name.trim() || ![r.threshold, r.for_seconds, r.repeat_minutes].every(Number.isFinite))) {
      setProblem("Every rule needs a name, a threshold, a duration and a repeat interval.");
      return;
    }
    if (inFlight.current) return;
    inFlight.current = true;
    setSaving(true);
    setProblem(null);
    try {
      rulesRead.mutate(await api<HealthRules>("/api/ops/health-rules", { method: "PUT", quiet: true, body: JSON.stringify({ rules }) }));
      setDraft(null);
      toast.success("Health rules saved");
    } catch (e) {
      setProblem(e instanceof ApiError ? e.message : "The rules could not be saved.");
    } finally {
      inFlight.current = false;
      setSaving(false);
    }
  };

  const metricOptions = Object.entries(info.metrics).map(([value, m]) => ({ value, label: m.label }));
  const columns: Column<Rule>[] = [
    { key: "enabled", header: "Enabled", width: "96px", cell: (r) => <Toggle checked={r.enabled} disabled={!canEdit} label={`Enable ${r.name}`} onChange={(v) => edit(rules.indexOf(r), { enabled: v })} /> },
    { key: "name", header: "Name", width: "164px", cell: (r) => <Input aria-label="Rule name" disabled={!canEdit} wrapperClassName="w-full" value={r.name} maxLength={80} invalid={!r.name.trim()} onChange={(e) => edit(rules.indexOf(r), { name: e.target.value })} /> },
    { key: "metric", header: "Metric", width: "212px", cell: (r) => <Select aria-label="Metric" disabled={!canEdit} className="w-full" value={r.metric} options={metricOptions} onChange={(v) => edit(rules.indexOf(r), { metric: v })} /> },
    { key: "when", header: "Fires when", width: "212px", cell: (r) => (
      <span className="flex items-center gap-2">
        <Select aria-label="Operator" disabled={!canEdit} className="!min-w-0 w-[68px] shrink-0" value={r.operator} options={info.operators.map((o) => ({ value: o, label: o }))} onChange={(v) => edit(rules.indexOf(r), { operator: v })} />
        <NumberInput label="Threshold" disabled={!canEdit} value={r.threshold} unit={shortUnit(info.metrics[r.metric]?.unit)} onChange={(v) => edit(rules.indexOf(r), { threshold: v })} />
      </span>
    ) },
    { key: "for", header: "For", width: "100px", cell: (r) => <NumberInput label="Duration in seconds" disabled={!canEdit} value={r.for_seconds} unit="s" onChange={(v) => edit(rules.indexOf(r), { for_seconds: v })} /> },
    { key: "repeat", header: "Repeat every", width: "120px", cell: (r) => <NumberInput label="Repeat interval in minutes" disabled={!canEdit} value={r.repeat_minutes} unit="min" onChange={(v) => edit(rules.indexOf(r), { repeat_minutes: v })} /> },
    { key: "now", header: "Now", width: "140px", cell: (r) => {
      const state = r.id ? info.state.find((s) => s.rule === r.id) : undefined;
      const value = info.values[r.metric];
      return (
        <span className="flex flex-wrap items-center gap-2" title={state?.firing && state.since ? `Firing since ${fmtWhen(state.since * 1000)}` : undefined}>
          <span className="tabular-nums">{value === null || value === undefined ? NO_DATA : value.toLocaleString(undefined, { maximumSignificantDigits: 4 })}</span>
          {state?.firing ? <Badge tone="err" dot>Firing</Badge> : r.enabled && r.id ? <Badge tone="ok">OK</Badge> : <Badge tone="neutral">Off</Badge>}
        </span>
      );
    } },
    ...(canEdit ? [{ key: "remove", header: <span className="sr-only">Remove</span>, width: "48px", cell: (r: Rule) => <IconButton size="sm" label={`Remove ${r.name}`} icon={<Trash2 />} onClick={() => setDraft(rules.filter((x) => x !== r))} /> }] : []),
  ];

  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-start gap-3 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-4 py-3 text-[var(--muted)]">
        <IconTile icon={<BellRing />} hue="blue" size="sm" />
        <p>
          When an enabled rule fires, it notifies through the notification center (the bell, plus any channels people pick in their <Link href="/settings/user/notifications" className="text-[var(--link)] hover:underline">notification settings</Link>)
          and to <Link href="/settings/webhooks" className="text-[var(--link)] hover:underline">webhooks</Link> subscribed to the platform.health event.
        </p>
      </div>
      {access === false && <p className="rounded-lg border border-[var(--accent-line)] bg-[var(--info-bg)] px-4 py-2 text-[13px]">You can see the rules and their current state. Only people with the admin.manage permission can change them.</p>}
      <Card title="Health rules" icon={<BellRing />} hue="amber" note="A rule fires when its metric stays past the threshold for the whole duration. Ratios are between 0 and 1, so 0.05 means 5 percent."
        action={canEdit && <Button size="sm" icon={<Plus />} onClick={() => setDraft([...rules, { ...NEW_RULE }])}>Add rule</Button>}>
        <div className="overflow-x-auto">
          <div className="min-w-[1010px]">
            <Table columns={columns} rows={rules} rowKey={(r, i) => `${r.id ?? "new"}:${i}`} rowClassName={(r) => (r.id && info.state.some((x) => x.rule === r.id && x.firing) ? "bg-[var(--err-bg)]" : undefined)} empty={<EmptyState compact title="No rules" description={canEdit ? "Add a rule to be told when something needs attention." : "No health rules have been set up."} />} />
          </div>
        </div>
        {problem && <p role="alert" className="mt-3 rounded-md border border-[var(--accent-6-line)] bg-[var(--err-bg)] px-3 py-2 text-[13px] text-[var(--err)]">{problem}</p>}
        {canEdit && (
          <div className="mt-4 flex items-center gap-2">
            <Button variant="primary" loading={saving} disabled={draft === null} onClick={() => void save()}>Save rules</Button>
            <Button disabled={draft === null || saving} onClick={() => { setDraft(null); setProblem(null); }}>Discard changes</Button>
            {draft !== null && <Badge tone="warn" dot>Unsaved changes</Badge>}
          </div>
        )}
      </Card>
    </div>
  );
}
