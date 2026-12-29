// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState, type ReactNode } from "react";
import { ChevronDown, ChevronRight, CircleCheck, CircleSlash, CircleX, Eye, GitCompareArrows, Route } from "lucide-react";
import { Badge, Chip, EmptyState, Table, cx, type Column } from "@/components/shell";
import type { DecisionResult, Policy } from "../types";
import { Card, Stat, StatRow, StatusChip } from "../ui";
import { DecisionView } from "./DecisionView";

/** The decision of one sample under the draft, and under the saved version when the two were compared. */
type SampleOutcome = { id: string; label: string; draft: DecisionResult; saved: DecisionResult | null };
export type SimulationRun = { items: SampleOutcome[]; policy: Policy; comparedTo: string | null };

const actionsOf = (r: DecisionResult) => JSON.stringify(r.actions.map((a) => a.action));

/** How a sample's decision differs from the saved version: "outcome", "actions" or null when it does not. */
function changeOf(o: SampleOutcome): "outcome" | "actions" | null {
  if (!o.saved) return null;
  if (o.saved.outcome !== o.draft.outcome) return "outcome";
  return actionsOf(o.saved) !== actionsOf(o.draft) ? "actions" : null;
}

const OUTCOMES: { key: DecisionResult["outcome"]; label: string; icon: ReactNode; hue: "emerald" | "amber" | "blue" | "rose" | "violet"; tone?: "ok" | "warn" | "err" }[] = [
  { key: "approved", label: "Auto-approved", icon: <CircleCheck />, hue: "emerald", tone: "ok" },
  { key: "review", label: "Sent to review", icon: <Eye />, hue: "amber", tone: "warn" },
  { key: "routed", label: "Routed", icon: <Route />, hue: "blue" },
  { key: "rejected", label: "Rejected", icon: <CircleX />, hue: "rose", tone: "err" },
  { key: "none", label: "No decision", icon: <CircleSlash />, hue: "violet" },
];

type Hit = { id: string; name: string; fired: number; errors: number };

function SampleRow({ item, run, defaultOpen, queueName }: { item: SampleOutcome; run: SimulationRun; defaultOpen: boolean; queueName: (id: string) => string }) {
  const [open, setOpen] = useState(defaultOpen);
  const change = changeOf(item);
  return (
    <li className="min-w-0 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] shadow-[var(--shadow-card)]">
      <button type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)} className="flex w-full cursor-pointer flex-wrap items-center gap-x-3 gap-y-1 rounded-xl px-3 py-2.5 text-left">
        {open ? <ChevronDown size={16} className="shrink-0 text-[var(--muted)]" /> : <ChevronRight size={16} className="shrink-0 text-[var(--muted)]" />}
        <span className="min-w-0 basis-[180px] truncate font-medium" title={item.label}>{item.label}</span>
        <StatusChip status={item.draft.outcome} />
        {change && (
          <Badge tone="warn" icon={<GitCompareArrows />}>
            {change === "outcome" ? `Was ${item.saved?.outcome}` : "Different actions"}
          </Badge>
        )}
        <span className="min-w-0 flex-1 basis-[240px] truncate text-[12px] text-[var(--muted)]" title={item.draft.explanation}>{item.draft.explanation}</span>
      </button>
      {open && (
        <div className="flex flex-col gap-4 border-t border-[var(--divider)] px-4 py-4">
          {item.saved && (
            <div className={cx("rounded-lg border px-3 py-2", change ? "border-[var(--accent-5-line)] bg-[var(--warn-bg)]" : "border-[var(--line)] bg-[var(--surface-2)]")}>
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium">Saved version {run.comparedTo}</span>
                <StatusChip status={item.saved.outcome} />
                <span className="text-[var(--muted)]">{change === "outcome" ? "decides differently" : change === "actions" ? "reaches the same outcome with other actions" : "decides the same"}</span>
              </div>
              <p className="mt-1 text-[12px] text-[var(--muted)]">{item.saved.explanation}</p>
            </div>
          )}
          <DecisionView result={item.draft} rules={run.policy.rules} queueName={queueName} />
        </div>
      )}
    </li>
  );
}

/** The outcome of a simulation: counts by outcome, how often each rule fired, and every sample with its full trace. */
export function SimulationResults({ run, queueName }: { run: SimulationRun; queueName: (id: string) => string }) {
  const [onlyChanged, setOnlyChanged] = useState(false);
  const { items } = run;
  const compared = run.comparedTo !== null;
  const changed = items.filter((o) => changeOf(o) !== null);
  const shown = onlyChanged ? changed : items;

  const counts = useMemo(() => {
    const draft: Record<string, number> = {};
    const saved: Record<string, number> = {};
    for (const o of items) {
      draft[o.draft.outcome] = (draft[o.draft.outcome] ?? 0) + 1;
      if (o.saved) saved[o.saved.outcome] = (saved[o.saved.outcome] ?? 0) + 1;
    }
    return { draft, saved };
  }, [items]);

  const hits = useMemo<Hit[]>(() => run.policy.rules.map((rule) => ({
    id: rule.id, name: rule.name || rule.id,
    fired: items.filter((o) => o.draft.fired.some((f) => f.rule_id === rule.id)).length,
    errors: items.filter((o) => o.draft.evaluated.some((e) => e.rule_id === rule.id && e.result === "error")).length,
  })), [items, run.policy.rules]);
  const byDefault = items.filter((o) => o.draft.fired.length === 0).length;

  const columns: Column<Hit>[] = [
    { key: "rule", header: "Rule", cell: (h) => <><div className="truncate font-medium" title={h.name}>{h.name}</div><div className="truncate font-mono text-[12px] text-[var(--muted)]">{h.id}</div></> },
    { key: "fired", header: `Fired (of ${items.length})`, width: "140px", align: "right", cell: (h) => h.fired },
    { key: "errors", header: "Errors", width: "90px", align: "right", cell: (h) => (h.errors > 0 ? <span className="text-[var(--err)]">{h.errors}</span> : 0) },
  ];

  return (
    <div className="flex flex-col gap-4" aria-label="Simulation results" role="region">
      <StatRow>
        {OUTCOMES.map((o) => (
          <Stat key={o.key} label={o.label} value={counts.draft[o.key] ?? 0} icon={o.icon} hue={o.hue} tone={o.tone}
            sub={compared ? `Saved version: ${counts.saved[o.key] ?? 0}` : undefined} />
        ))}
      </StatRow>

      <Card title="Rule hits" hint={`How many of the ${items.length} samples each rule fired for.`} flush>
        <Table columns={columns} rows={hits} rowKey={(h) => h.id} minWidth={420}
          empty={<EmptyState compact art="list" title="This policy has no rules" description={`All ${items.length} samples got the default actions.`} />} />
        {hits.length > 0 && <p className="px-4 pb-3 pt-2 text-[12px] text-[var(--muted)]">{byDefault} of {items.length} samples fired no rule and got the default actions.</p>}
      </Card>

      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-[14px] font-semibold">Samples</h3>
        {compared && (
          <>
            <span className="text-[12px] text-[var(--muted)]" aria-live="polite">{changed.length === 0 ? `Every sample decides the same as saved version ${run.comparedTo}.` : `${changed.length} of ${items.length} decide differently from saved version ${run.comparedTo}.`}</span>
            <div className="flex-1" />
            <Chip selected={onlyChanged} onClick={() => setOnlyChanged((v) => !v)} disabled={changed.length === 0 && !onlyChanged}>Only changed</Chip>
          </>
        )}
      </div>
      {shown.length === 0 ? <EmptyState compact art="search" title="No sample differs from the saved version" /> : (
        <ul className="flex flex-col gap-2.5">
          {shown.map((o) => <SampleRow key={o.id} item={o} run={run} defaultOpen={items.length === 1} queueName={queueName} />)}
        </ul>
      )}
    </div>
  );
}
