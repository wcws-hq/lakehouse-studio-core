// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo } from "react";
import Link from "next/link";
import { ArrowUpRight, Gavel } from "lucide-react";
import { Badge, Table, type Column } from "@/components/shell";
import { Card, JsonBlock, KeyValueList, Notice, StatusChip } from "../ui";
import { projectHref } from "../ProjectShell";
import type { ConfigVersion, DecisionResult, Policy, QueueRecord, ReviewItemDetail } from "../types";
import { useViewer } from "./context";
import { useResource } from "./data";
import { ResultGate } from "./ResultGate";
import { formatValue } from "./model";

type TraceRow = { id: string; name: string; when: string; result: boolean | "error"; error: string | null; fired: boolean };

/** One review item the decision created: its status, the queue it waits in and a link that opens it. */
function ReviewItemLink({ itemId }: { itemId: string }) {
  const { projectId } = useViewer();
  const item = useResource<ReviewItemDetail>(`/api/docintel/review/items/${encodeURIComponent(itemId)}`);
  const queueId = item.data?.item.queue_id ?? null;
  const queue = useResource<QueueRecord>(queueId ? `/api/docintel/queues/${encodeURIComponent(queueId)}` : null);
  if (item.error && !item.data) return <li className="text-[13px] text-[var(--muted)]">Review item {itemId} could not be read: {item.error}</li>;
  if (!item.data) return <li className="text-[13px] text-[var(--muted)]" role="status">Loading the review item...</li>;
  const it = item.data.item;
  return (
    <li className="flex flex-wrap items-center gap-2 text-[13px]">
      <StatusChip status={it.status} />
      <span className="text-[var(--muted)]">in {queue.data ? queue.data.name : "its queue"}</span>
      <Link href={`${projectHref(projectId, "review", it.queue_id)}?item=${encodeURIComponent(it.id)}`} className="ml-auto inline-flex items-center gap-1 text-[var(--accent-text)] hover:underline">
        Open in review <ArrowUpRight size={14} aria-hidden />
      </Link>
      {it.reason && <span className="basis-full break-words text-[12px] text-[var(--muted)]">{it.reason}</span>}
    </li>
  );
}

function DecisionBody({ decision }: { decision: DecisionResult }) {
  const { run } = useViewer();
  const ref = decision.policy_ref ?? run?.versions.policy_ref ?? null;
  const policy = useResource<ConfigVersion>(ref ? `/api/docintel/policies/${encodeURIComponent(ref.id)}/versions/${encodeURIComponent(ref.version)}` : null);
  const trace = useMemo<TraceRow[]>(() => {
    const rules = new Map(((policy.data?.body as Policy | null | undefined)?.rules ?? []).map((r) => [r.id, r]));
    const fired = new Map(decision.fired.map((f) => [f.rule_id, f]));
    return decision.evaluated.map((e) => ({
      id: e.rule_id, name: rules.get(e.rule_id)?.name || fired.get(e.rule_id)?.name || e.rule_id, when: rules.get(e.rule_id)?.when ?? fired.get(e.rule_id)?.expression ?? "",
      result: e.result, error: e.error ?? null, fired: fired.has(e.rule_id),
    }));
  }, [decision, policy.data]);
  const columns: Column<TraceRow>[] = [
    { key: "rule", header: "Rule", width: "34%", cell: (r) => <span className="font-medium" title={r.id}>{r.name}</span> },
    {
      key: "result", header: "Result", width: "26%",
      cell: (r) => (r.result === "error" ? <Badge tone="err" dot>Error</Badge> : r.fired ? <Badge tone="ok" dot>Fired</Badge> : r.result ? <Badge tone="info" dot>Matched</Badge> : <Badge>Not matched</Badge>),
    },
    { key: "when", header: "Condition", cell: (r) => (r.result === "error" && r.error ? <span className="text-[var(--err)]" title={r.error}>{r.error}</span> : <code className="font-mono text-[12px] text-[var(--muted)]" title={r.when}>{r.when || "-"}</code>) },
  ];
  const reviews = run?.review_item_ids.length ? run.review_item_ids : decision.review_item_ids;

  return (
    <div className="flex h-full min-h-0 flex-col gap-3 overflow-auto p-3">
      <Card title="Outcome" hint={ref ? `${ref.name}@${ref.version}` : undefined} icon={<Gavel />} hue="amber" actions={decision.dry_run ? <Badge tone="warn">Dry run</Badge> : undefined}>
        <div className="flex items-center gap-2"><StatusChip status={decision.outcome} /></div>
        {decision.explanation && <p className="mt-2 whitespace-pre-wrap break-words text-[13px] leading-5">{decision.explanation}</p>}
        {decision.dry_run && <Notice tone="info" className="mt-3">This was a dry run: nothing was executed and no review item was created.</Notice>}
      </Card>

      {reviews.length > 0 && (
        <Card title="Review" hint="The decision sent this document to a person">
          <ul className="m-0 flex list-none flex-col gap-2 p-0">{reviews.map((id) => <ReviewItemLink key={id} itemId={id} />)}</ul>
        </Card>
      )}

      <Card title="Rule trace" hint={`${decision.evaluated.length} ${decision.evaluated.length === 1 ? "rule" : "rules"} evaluated, ${decision.fired.length} fired`} flush>
        <Table columns={columns} rows={trace} rowKey={(r) => r.id} minWidth={420} density="dense"
          empty={<div className="px-4 py-6 text-center text-[var(--muted)]">No rule was evaluated. The policy has no enabled rules, so only its default actions apply.</div>} />
      </Card>

      {decision.fired.length > 0 && (
        <Card title="Fired rules" hint="Why each one matched">
          <ul className="m-0 flex list-none flex-col gap-4 p-0">
            {decision.fired.map((f) => (
              <li key={f.rule_id}>
                <div className="text-[13px] font-semibold">{f.name || f.rule_id}</div>
                <code className="mt-1 block break-words rounded bg-[var(--surface-3)] px-2 py-1 font-mono text-[12px]">{f.expression}</code>
                {f.explanation && <p className="mt-1.5 break-words text-[13px] text-[var(--muted)]">{f.explanation}</p>}
                {Object.keys(f.bindings).length > 0 && (
                  <div className="mt-2">
                    <div className="mb-1 text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">Values it read</div>
                    <KeyValueList rows={Object.entries(f.bindings).map(([k, v]) => [<code key={k} className="font-mono text-[12px]">{k}</code>, formatValue(v) || "-"])} />
                  </div>
                )}
              </li>
            ))}
          </ul>
        </Card>
      )}

      <Card title="Actions" hint={decision.dry_run ? "What would happen" : "What was done"}>
        {decision.actions.length === 0 ? (
          <p className="text-[13px] text-[var(--muted)]">No action was planned.</p>
        ) : (
          <ul className="m-0 flex list-none flex-col gap-3 p-0">
            {decision.actions.map((a, i) => (
              <li key={i} className="rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-2.5">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge tone="info">{a.action.type.replace(/_/g, " ")}</Badge>
                  {a.error ? <Badge tone="err" dot>Failed</Badge> : a.executed ? <Badge tone="ok" dot>Executed</Badge> : <Badge tone="neutral">{decision.dry_run ? "Planned, not run" : "Planned"}</Badge>}
                  {a.rule_id && <span className="text-[12px] text-[var(--muted)]">from {a.rule_id}</span>}
                </div>
                {a.reason && <p className="mt-1.5 break-words text-[13px]">{a.reason}</p>}
                {a.error && <p className="mt-1 break-words text-[12px] text-[var(--err)]">{a.error}</p>}
                {Object.keys(a.action.params).length > 0 && <JsonBlock value={a.action.params} maxHeight={140} className="mt-2" />}
                {Object.keys(a.result).length > 0 && (
                  <details className="mt-2">
                    <summary className="cursor-pointer text-[12px] text-[var(--muted)]">Result</summary>
                    <JsonBlock value={a.result} maxHeight={180} className="mt-1.5" />
                  </details>
                )}
              </li>
            ))}
          </ul>
        )}
      </Card>

      {decision.llm && (
        <Card title="Model consultation" hint="The model was asked because confidence was low">
          <KeyValueList rows={[
            ["Used", decision.llm.used === false ? "No" : "Yes"],
            ["Model", formatValue(decision.llm.model) || "-"],
            ["Action", formatValue(decision.llm.action) || "-"],
          ]} />
          {typeof decision.llm.rationale === "string" && decision.llm.rationale && <p className="mt-2 whitespace-pre-wrap break-words text-[13px] leading-5">{decision.llm.rationale}</p>}
        </Card>
      )}
    </div>
  );
}

/** The decision of the run: the outcome and why, every rule that was evaluated and which fired with the values it read, the planned or executed actions, the model's part, and the review items it created. */
export function DecisionTab() {
  const { run } = useViewer();
  return (
    <ResultGate what="decision" present={!!run?.decision} hint="This run did not apply a decision policy: the project has no default policy, or the decision step was skipped. Choose a policy when you re-run.">
      {run?.decision && <DecisionBody decision={run.decision} />}
    </ResultGate>
  );
}
