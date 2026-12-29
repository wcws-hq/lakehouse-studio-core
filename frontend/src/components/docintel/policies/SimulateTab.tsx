// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import { FileJson, FlaskConical, Play, Table2 } from "lucide-react";
import { Button, Skeleton } from "@/components/shell";
import type { ConfigCtx } from "../ConfigEditorFrame";
import { send, useDocAccess, useFetch } from "../api";
import { useProjectCtx } from "../ProjectShell";
import type { DecisionResult, DocumentRow, Page, Policy, QueueRecord } from "../types";
import { Card, JsonBlock, LoadError, Notice, fmtMs } from "../ui";
import { DecisionView } from "./DecisionView";
import { DocumentPicker, type Picked } from "./DocumentPicker";
import { FactsSamples, parseFacts } from "./FactsSamples";
import { usePolicyHints } from "./hooks";
import { factsTemplate } from "./model";
import { SimulationResults, type SimulationRun } from "./SimulationResults";

const MAX_SAMPLES = 200;

type DryRun = { doc: DocumentRow; result: DecisionResult; policy: Policy };

/**
 * The Simulate tab of the policy editor: decide real documents (their latest results) and hand written facts with the working draft, without
 * executing anything, and see for every sample which rules fired and why. When the draft differs from the saved version, both are run so the
 * changes show.
 */
export function SimulateTab({ ctx }: { ctx: ConfigCtx<Policy> }) {
  const { project } = useProjectCtx();
  const access = useDocAccess();
  const hints = usePolicyHints();
  const queues = useFetch<Page<QueueRecord>>(`/api/docintel/queues?project_id=${encodeURIComponent(project.id)}`);
  const queueName = (id: string) => queues.data?.items.find((q) => q.id === id)?.name ?? id;

  const [picked, setPicked] = useState<Picked>({});
  const [factsText, setFactsText] = useState("");
  const facts = useMemo(() => parseFacts(factsText), [factsText]);
  const template = useMemo(() => factsTemplate(hints.fields, hints.labels), [hints]);

  const latest = ctx.record.latest?.version ?? null;
  const differs = ctx.dirty || ctx.version !== latest;
  const [compare, setCompare] = useState(true);
  const comparing = differs && compare && latest !== null;

  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [run, setRun] = useState<SimulationRun | null>(null);
  const [dry, setDry] = useState<DryRun | null>(null);
  const [dryBusy, setDryBusy] = useState<string | null>(null);
  const [dryError, setDryError] = useState<string | null>(null);
  const dryCard = useRef<HTMLDivElement>(null);
  useEffect(() => { if (dry) dryCard.current?.scrollIntoView({ behavior: "smooth", block: "nearest" }); }, [dry]);

  const ids = Object.keys(picked);
  const total = ids.length + facts.samples.length;
  const canRun = !!access?.run;
  const blocker = !canRun && access ? "Your role cannot run simulations." : facts.error ? "Fix the JSON of the facts first." : total === 0 ? "Select a document or write a facts sample." : total > MAX_SAMPLES ? `At most ${MAX_SAMPLES} samples per run.` : null;

  async function simulate() {
    const samples = [...ids, ...facts.samples];
    const labels = [...ids.map((id) => picked[id]), ...facts.samples.map((s, i) => (typeof s.filename === "string" && s.filename ? `Sample ${i + 1} (${s.filename})` : `Sample ${i + 1}`))];
    const policy = ctx.body;
    setRunning(true);
    setError(null);
    try {
      const draft = await send<Page<DecisionResult>>("POST", "/api/docintel/policies/simulate", { policy, samples, project_id: project.id }, true);
      const saved = comparing ? await send<Page<DecisionResult>>("POST", "/api/docintel/policies/simulate", { policy: { id: ctx.record.id, version: latest }, samples, project_id: project.id }, true) : null;
      setRun({ items: draft.items.map((d, i) => ({ id: String(i), label: labels[i] ?? `Sample ${i + 1}`, draft: d, saved: saved?.items[i] ?? null })), policy, comparedTo: saved ? latest : null });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setRunning(false);
    }
  }

  async function dryRun(doc: DocumentRow) {
    const policy = ctx.body;
    setDryBusy(doc.id);
    setDryError(null);
    try {
      const result = await send<DecisionResult>("POST", "/api/docintel/decide", { policy, document_id: doc.id, dry_run: true, project_id: project.id }, true);
      setDry({ doc, result, policy });
    } catch (e) {
      setDry(null);
      setDryError(`${doc.filename}: ${(e as Error).message}`);
    } finally {
      setDryBusy(null);
    }
  }

  return (
    <div className="flex flex-col gap-5">
      <p className="text-[var(--muted)]">
        Try the policy as it is in the editor, including changes you have not saved. Nothing is executed: no review item is created, no job started and no row written.
        Documents are decided on their latest results; process a document first if it has none.
      </p>

      <Card title="Documents" icon={<Table2 />} hue="blue" hint="Tick documents to simulate on, or press Dry run on one for the full account of its decision.">
        <DocumentPicker picked={picked} onChange={setPicked} onDryRun={(d) => void dryRun(d)} dryRunning={dryBusy} canRun={canRun} />
      </Card>

      {dryError && <LoadError compact title="The dry run failed" message={dryError} />}
      {dry && (
        <div ref={dryCard}>
          <Card title={`Dry run of ${dry.doc.filename}`} icon={<FlaskConical />} hue="violet" hint="Decided with the draft on the latest results of this document."
            actions={<Button size="sm" variant="ghost" onClick={() => setDry(null)}>Close</Button>}>
            <div className="flex flex-col gap-4">
              <DecisionView result={dry.result} rules={dry.policy.rules} queueName={queueName} />
              <details className="text-[13px]">
                <summary className="cursor-pointer text-[var(--muted)]">Raw decision and timing ({fmtMs(dry.result.usage.total_ms)})</summary>
                <JsonBlock value={dry.result} className="mt-2" />
              </details>
            </div>
          </Card>
        </div>
      )}

      <Card title="Facts" icon={<FileJson />} hue="cyan" hint="Write the facts of imaginary documents to test an edge case.">
        <FactsSamples text={factsText} onChange={setFactsText} template={template} parseError={facts.error} modelKey={`docintel-facts-${ctx.record.id}`} />
      </Card>

      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <Button variant="primary" icon={<Play />} loading={running} disabled={blocker !== null} onClick={() => void simulate()}>
          {total === 0 ? "Run simulation" : `Run simulation on ${total} ${total === 1 ? "sample" : "samples"}`}
        </Button>
        {differs && latest !== null && (
          <label className="flex cursor-pointer items-center gap-2">
            <input type="checkbox" checked={compare} onChange={(e) => setCompare(e.target.checked)} className="size-4 cursor-pointer accent-[var(--accent)]" />
            <span>Also run saved version {latest} and show what changes{ctx.dirty ? "" : " (you are viewing an older version)"}</span>
          </label>
        )}
        {blocker && <span className="text-[12px] text-[var(--muted)]">{blocker}</span>}
      </div>

      {ctx.body.llm.enabled && <Notice tone="info">The model decision is on. A sample that the rules leave undecided consults the model, which uses tokens even in a simulation.</Notice>}
      {ctx.errors.length > 0 && <Notice tone="warn">The draft has validation errors (see above). The server may refuse to simulate it until they are fixed.</Notice>}
      {error && <LoadError title="The simulation failed" message={error} onRetry={() => void simulate()} />}
      {running && !run && <Skeleton className="h-40 rounded-xl" />}
      {run && <SimulationResults run={run} queueName={queueName} />}
    </div>
  );
}
