// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { FlaskConical, Play, Rocket } from "lucide-react";
import { Button, Dialog, Field, Select, toast, type SelectOption } from "@/components/shell";
import { Segmented } from "@/components/ml/ui";
import { send, useRun } from "../api";
import { ConfigRefPicker, cleanRef } from "../ConfigRefPicker";
import { useProjectCtx } from "../ProjectShell";
import { LoadError, Notice, PaneSkeleton, StatusChip } from "../ui";
import type { ClassifyOptions, ConfigKind, ConfigRef, ExtractOptions, ParseOptions, ProcessOptions, RunRecord } from "../types";
import { OutcomeDiff } from "./OutcomeDiff";

const KINDS: ConfigKind[] = ["schema", "taxonomy", "policy"];
const ENGINES: SelectOption<string>[] = [
  { value: "", label: "Project default" }, { value: "auto", label: "Automatic", description: "Hybrid when a model is available, else rules" }, { value: "rules", label: "Rules only", description: "No model" },
  { value: "llm", label: "Model only" }, { value: "hybrid", label: "Rules and model" },
];
const CLASSIFY_ENGINES: SelectOption<string>[] = [
  { value: "", label: "Taxonomy default" }, { value: "auto", label: "Automatic" }, { value: "llm", label: "Model" }, { value: "embedding", label: "Embeddings" },
  { value: "local", label: "Trained classifier" }, { value: "ensemble", label: "Ensemble" },
];

const hasChoice = (c: Record<ConfigKind, ConfigRef | null>): boolean => KINDS.some((k) => c[k] !== null);

/** The run being followed: progress while it runs, then the outcome compared with the run that was on screen. */
function RunOutcome({ runId, base, dry, onRunReal, onUse, onCancelled }: { runId: string; base: RunRecord | null; dry: boolean; onRunReal: () => void; onUse: (run: RunRecord) => void; onCancelled: () => void }) {
  const { run, error } = useRun(runId);
  const [cancelling, setCancelling] = useState(false);
  if (error && !run) return <LoadError compact title="The run could not be followed" message={error} />;
  if (!run) return <PaneSkeleton rows={4} />;
  const running = run.status === "queued" || run.status === "running";
  const step = run.progress.step ? String(run.progress.step) : "starting";
  const done = Number(run.progress.done ?? 0);
  const total = Number(run.progress.total ?? 0);
  const cancel = async () => {
    setCancelling(true);
    try {
      await send<RunRecord>("POST", `/api/docintel/runs/${encodeURIComponent(runId)}/cancel`);
      toast.info("The run was canceled");
      onCancelled();
    } catch {
      setCancelling(false);
    }
  };
  if (running) {
    return (
      <div className="flex flex-col gap-3" role="status" aria-live="polite">
        <div className="flex items-center gap-2"><StatusChip status={run.status} /><span className="text-[13px] text-[var(--muted)]">Step: {step}</span></div>
        <div className="h-1.5 overflow-hidden rounded-full bg-[var(--surface-4)]"><div className="h-full rounded-full bg-[var(--accent)] transition-[width]" style={{ width: `${total > 0 ? Math.max(4, (done / total) * 100) : 8}%` }} /></div>
        <div><Button size="sm" loading={cancelling} onClick={() => void cancel()}>Cancel the run</Button></div>
      </div>
    );
  }
  if (run.status === "failed" || run.status === "cancelled") {
    return <Notice tone="err"><span className="font-medium">{run.status === "failed" ? "The run failed" : "The run was canceled"}.</span> {run.error?.message ?? ""}</Notice>;
  }
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <StatusChip status={run.status} />
        <span className="text-[13px] text-[var(--muted)]">{dry ? "Dry run: nothing was executed and no review item was created." : "The result is recorded and its actions ran."}</span>
        <div className="ml-auto flex items-center gap-2">
          {dry && <Button size="sm" icon={<Rocket />} onClick={onRunReal}>Run for real</Button>}
          {!dry && <Button size="sm" variant="primary" onClick={() => onUse(run)}>Show the new result</Button>}
        </div>
      </div>
      {base ? <OutcomeDiff before={base} after={run} beforeName="Before" afterName="Now" /> : <Notice tone="info">There is no earlier result to compare with.</Notice>}
    </div>
  );
}

/**
 * Runs the document again with other versions of the schema, taxonomy and policy and other options, follows its progress, and shows what changed against the
 * result on screen. A dry run decides without executing actions or creating review items; "Run for real" repeats it with its effects.
 */
export function RerunDialog({ documentId, projectId, base: baseProp, parseOptions, onClose, onStarted, onUse }: {
  documentId: string; projectId: string;
  /** The run being shown when the dialog opened, the baseline of the comparison. The viewer follows the newest run, so it is kept here once and not read again. */
  base: RunRecord | null;
  /** Options of the stored parse, kept when the file is parsed again. */
  parseOptions: Record<string, unknown>;
  onClose: () => void;
  /** A run was started: the caller refreshes its list of runs. */
  onStarted: () => void;
  onUse: (run: RunRecord) => void;
}) {
  const { project } = useProjectCtx();
  const [base] = useState(baseProp);
  const [choices, setChoices] = useState<Record<ConfigKind, ConfigRef | null>>({ schema: null, taxonomy: null, policy: null });
  const [engine, setEngine] = useState("");
  const [classifyEngine, setClassifyEngine] = useState("");
  const [reparse, setReparse] = useState(false);
  const [reuse, setReuse] = useState(false);
  const [dry, setDry] = useState(true);
  const [starting, setStarting] = useState(false);
  const [started, setStarted] = useState<{ id: string; dry: boolean } | null>(null);
  const summary = hasChoice(choices) ? 1 : 0;

  const start = async (asDry: boolean) => {
    setStarting(true);
    try {
      const options: Partial<ProcessOptions> = {
        schema_ref: cleanRef(choices.schema), taxonomy_ref: cleanRef(choices.taxonomy), policy_ref: cleanRef(choices.policy), dry_run: asDry, reuse, wait: false,
        ...(reparse ? { parse: { ...parseOptions, reparse: true } as Partial<ParseOptions> } : {}),
        ...(engine ? { extract: { ...project.settings.extract, engine: engine as ExtractOptions["engine"] } } : {}),
        ...(classifyEngine ? { classify: { ...project.settings.classify, engine: classifyEngine as NonNullable<ClassifyOptions["engine"]> } } : {}),
      };
      const run = await send<RunRecord>("POST", "/api/docintel/process", { document_id: documentId, project_id: projectId, options });
      setStarted({ id: run.id, dry: asDry });
      onStarted();
    } catch {
      // the failure was shown as a toast; the form stays for another try
    } finally {
      setStarting(false);
    }
  };

  return (
    <Dialog title="Run again" width={started ? 860 : 620} onClose={onClose}
      description={started ? undefined : "Choose the versions and options, then compare the new outcome with the result on screen."}
      footer={started
        ? <Button onClick={onClose}>Close</Button>
        : <><Button onClick={onClose}>Cancel</Button><Button variant="primary" icon={dry ? <FlaskConical /> : <Play />} loading={starting} onClick={() => void start(dry)}>{dry ? "Start dry run" : "Run for real"}</Button></>}>
      {started ? (
        <RunOutcome key={started.id} runId={started.id} base={base} dry={started.dry} onRunReal={() => { setStarted(null); setDry(false); }} onUse={(run) => { onUse(run); onClose(); }} onCancelled={onStarted} />
      ) : (
        <div className="flex flex-col gap-4">
          {KINDS.map((k) => <ConfigRefPicker key={k} kind={k} projectId={projectId} value={choices[k]} noneLabel="Project default" onChange={(c) => setChoices((s) => ({ ...s, [k]: c }))} />)}
          <div className="grid grid-cols-2 gap-2">
            <Field label="Extraction engine" hint={summary === 0 ? "What is not chosen follows the project settings." : undefined}>
              <Select<string> aria-label="Extraction engine" value={engine} options={ENGINES} onChange={setEngine} className="w-full" />
            </Field>
            <Field label="Classification engine">
              <Select<string> aria-label="Classification engine" value={classifyEngine} options={CLASSIFY_ENGINES} onChange={setClassifyEngine} className="w-full" />
            </Field>
          </div>
          <div className="flex flex-col gap-2 text-[13px]">
            <label className="flex cursor-pointer items-start gap-2"><input type="checkbox" className="mt-0.5 accent-[var(--accent)]" checked={reparse} onChange={(e) => setReparse(e.target.checked)} /><span>Parse the file again<span className="block text-[12px] text-[var(--muted)]">Ignores the cached parse. The stored text and boxes are replaced.</span></span></label>
            <label className="flex cursor-pointer items-start gap-2"><input type="checkbox" className="mt-0.5 accent-[var(--accent)]" checked={reuse} onChange={(e) => setReuse(e.target.checked)} /><span>Reuse an identical earlier result<span className="block text-[12px] text-[var(--muted)]">Off by default so the run really happens. Dry runs never reuse.</span></span></label>
          </div>
          <div>
            <div className="mb-1 font-medium">Mode</div>
            <Segmented value={dry ? "dry" : "real"} onChange={(v) => setDry(v === "dry")} options={[{ value: "dry", label: "Dry run" }, { value: "real", label: "Run for real" }]} />
            <p className="mt-1.5 text-[12px] text-[var(--muted)]">{dry ? "Decides and reports what would happen. No action is executed, no review item is created and no result row is written." : "Executes the actions of the policy, creates review items and writes the result row."}</p>
          </div>
        </div>
      )}
    </Dialog>
  );
}
