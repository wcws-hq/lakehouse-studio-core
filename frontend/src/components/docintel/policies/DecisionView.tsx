// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo } from "react";
import { Badge, Table, type Column } from "@/components/shell";
import type { DecisionResult, PolicyRule } from "../types";
import { Notice, StatusChip, fmtNum } from "../ui";
import { describeAction } from "./model";

type TraceRow = { id: string; name: string; state: "fired" | "not_matched" | "error" | "not_evaluated"; detail: string; bindings: Record<string, unknown> };

/** What the model consult of a decision reports (`DecisionResult.llm`). */
type LlmConsult = { used?: boolean; model?: string | null; rationale?: string; action?: string | null; confidence?: number | null; tokens?: { in: number; out: number }; reason?: string; error?: string | null };

const CONSULT_REASON: Record<string, string> = { no_rule_fired: "No rule fired", low_confidence: "Confidence was below the threshold" };

const STATE_CHIP: Record<TraceRow["state"], { label: string; tone: "ok" | "neutral" | "err" | "warn" }> = {
  fired: { label: "Fired", tone: "ok" }, not_matched: { label: "Not matched", tone: "neutral" }, error: { label: "Error", tone: "err" }, not_evaluated: { label: "Not evaluated", tone: "warn" },
};

/** One row per rule of the policy: whether it fired, did not match, failed, or was never reached. */
function traceRows(result: DecisionResult, rules: PolicyRule[]): TraceRow[] {
  const ids = new Set(rules.map((r) => r.id));
  const known = rules.map((rule): TraceRow => {
    const ev = result.evaluated.find((e) => e.rule_id === rule.id);
    const fired = result.fired.find((f) => f.rule_id === rule.id);
    const name = rule.name || rule.id;
    if (fired) return { id: rule.id, name, state: "fired", detail: fired.explanation, bindings: fired.bindings };
    if (!ev) return { id: rule.id, name, state: "not_evaluated", detail: rule.enabled ? "An earlier rule stopped the evaluation." : "The rule is disabled.", bindings: {} };
    if (ev.result === "error") return { id: rule.id, name, state: "error", detail: ev.error ?? "The condition could not be evaluated.", bindings: {} };
    return { id: rule.id, name, state: ev.result ? "fired" : "not_matched", detail: ev.result ? "" : "The condition was false for these facts.", bindings: {} };
  });
  const extra = result.evaluated.filter((e) => !ids.has(e.rule_id)).map((e): TraceRow => {
    const fired = result.fired.find((f) => f.rule_id === e.rule_id);
    return { id: e.rule_id, name: e.rule_id, state: fired ? "fired" : e.result === "error" ? "error" : "not_matched", detail: fired?.explanation ?? e.error ?? "", bindings: fired?.bindings ?? {} };
  });
  return [...known, ...extra];
}

const COLUMNS: Column<TraceRow>[] = [
  { key: "rule", header: "Rule", width: "26%", cell: (r) => <><div className="truncate font-medium" title={r.name}>{r.name}</div><div className="truncate font-mono text-[12px] text-[var(--muted)]" title={r.id}>{r.id}</div></> },
  { key: "state", header: "Result", width: "130px", cell: (r) => <Badge tone={STATE_CHIP[r.state].tone} dot={STATE_CHIP[r.state].tone !== "neutral"}>{STATE_CHIP[r.state].label}</Badge> },
  {
    key: "why", header: "Why",
    cell: (r) => (
      <div className="min-w-0 whitespace-normal py-1.5 leading-5">
        {r.detail && <div className={r.state === "error" ? "text-[var(--err)]" : undefined}>{r.detail}</div>}
        {Object.keys(r.bindings).length > 0 && (
          <div className="mt-1 flex flex-wrap gap-1.5">
            {Object.entries(r.bindings).map(([k, v]) => <code key={k} className="rounded bg-[var(--surface-3)] px-1.5 font-mono text-[12px]">{k} = {JSON.stringify(v)}</code>)}
          </div>
        )}
      </div>
    ),
  },
];

/** The full account of one decision: the outcome and the sentence behind it, the trace of every rule, the planned actions and the model consult. */
export function DecisionView({ result, rules, queueName }: { result: DecisionResult; rules: PolicyRule[]; queueName?: (id: string) => string }) {
  const rows = useMemo(() => traceRows(result, rules), [result, rules]);
  const llm = result.llm as LlmConsult | null;
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <StatusChip status={result.outcome} />
        <p className="min-w-0 flex-1 basis-[260px] text-[13px]">{result.explanation || "No explanation was recorded."}</p>
      </div>

      <section aria-label="Rule trace">
        <h4 className="mb-1.5 text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">Rule trace</h4>
        <div className="rounded-lg border border-[var(--line)]">
          <Table columns={COLUMNS} rows={rows} rowKey={(r) => r.id} minWidth={560} empty={<div className="px-3 py-4 text-[var(--muted)]">This policy has no rules, so only its default actions apply.</div>} />
        </div>
      </section>

      <section aria-label="Planned actions">
        <h4 className="mb-1.5 flex flex-wrap items-center gap-2 text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">
          {result.dry_run ? "Planned actions" : "Actions"}
          {result.dry_run && <Badge tone="info">Dry run</Badge>}
        </h4>
        {result.dry_run && <p className="mb-2 text-[12px] text-[var(--muted)]">Nothing was executed and no review item was created.</p>}
        {result.actions.length === 0 ? <p className="text-[var(--muted)]">No action was planned.</p> : (
          <ol className="flex flex-col gap-1.5">
            {result.actions.map((a, i) => (
              <li key={i} className="rounded-lg border border-[var(--line)] bg-[var(--surface-2)] px-3 py-2">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium">{describeAction(a.action, queueName)}</span>
                  <span className="text-[12px] text-[var(--muted)]">{a.rule_id ? `from rule ${a.rule_id}` : "from the default actions or the model"}</span>
                  {a.executed && <Badge tone="ok">Executed</Badge>}
                </div>
                {a.reason && <div className="text-[12px] text-[var(--muted)]">{a.reason}</div>}
                {a.error && <div className="text-[12px] text-[var(--err)]">{a.error}</div>}
                {Object.keys(a.action.params).length > 0 && <code className="mt-1 block truncate font-mono text-[12px] text-[var(--muted)]" title={JSON.stringify(a.action.params)}>{JSON.stringify(a.action.params)}</code>}
              </li>
            ))}
          </ol>
        )}
      </section>

      {llm && (
        <section aria-label="Model consult">
          <h4 className="mb-1.5 text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">Model consult</h4>
          {llm.error ? <Notice tone="warn">The model was consulted but could not decide: {llm.error}</Notice> : (
            <div className="rounded-lg border border-[var(--line)] bg-[var(--surface-2)] px-3 py-2">
              <div className="flex flex-wrap items-center gap-2">
                <Badge tone={llm.used ? "info" : "neutral"}>{llm.used ? "Used" : "Not used"}</Badge>
                {llm.model && <span className="font-mono text-[12px]">{llm.model}</span>}
                {llm.reason && <span className="text-[12px] text-[var(--muted)]">{CONSULT_REASON[llm.reason] ?? llm.reason}</span>}
              </div>
              {llm.action && <div className="mt-1">Suggested action: <span className="font-medium">{llm.action}</span>{llm.confidence != null && <span className="text-[var(--muted)]"> ({Math.round(llm.confidence * 100)}% sure)</span>}</div>}
              {llm.rationale && <p className="mt-1 text-[var(--muted)]">{llm.rationale}</p>}
              {llm.tokens && <div className="mt-1 text-[12px] text-[var(--faint)]">{fmtNum(llm.tokens.in)} tokens in, {fmtNum(llm.tokens.out)} out</div>}
            </div>
          )}
        </section>
      )}
    </div>
  );
}
