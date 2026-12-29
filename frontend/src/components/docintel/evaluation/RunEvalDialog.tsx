// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState } from "react";
import { ArrowRight, Play, Square } from "lucide-react";
import { Button, Dialog, Field, Input, Select, toast } from "@/components/shell";
import { Toggle } from "@/components/ingestion/parts";
import { send, useFetch } from "../api";
import { projectHref } from "../ProjectShell";
import { Notice, StatusChip } from "../ui";
import type { ClassifyOptions, ConfigRef, DocMeta, EvalRunRecord, EvalSetRecord, ExtractOptions } from "../types";
import { ConfigRefPicker, cleanRef } from "../ConfigRefPicker";
import { GateChip } from "./shared";
import { ACTIVE_EVAL, EvalProgressBar } from "./RunProgress";

const EXTRACT_ENGINES: { value: ExtractOptions["engine"]; label: string }[] = [
  { value: "auto", label: "Automatic" }, { value: "rules", label: "Rules only" }, { value: "llm", label: "Model only" }, { value: "hybrid", label: "Rules and model" },
];
const CLASSIFY_ENGINES: { value: string; label: string }[] = [
  { value: "", label: "The taxonomy's policy" }, { value: "auto", label: "Automatic" }, { value: "llm", label: "Model" }, { value: "embedding", label: "Embeddings" },
  { value: "local", label: "Trained local classifier" }, { value: "ensemble", label: "Ensemble" },
];

/** Follows a started run: progress while it works, Cancel, and the way to its results when it ends. */
function Following({ first, set, onChanged }: { first: EvalRunRecord; set: EvalSetRecord; onChanged: () => void }) {
  const [stopping, setStopping] = useState(false);
  const [canceled, setCanceled] = useState<EvalRunRecord | null>(null);
  const [live, setLive] = useState(true);
  const poll = useFetch<EvalRunRecord>(`/api/docintel/eval/runs/${encodeURIComponent(first.id)}`, live ? 1500 : 0);
  const latest = poll.data && poll.data.id === first.id ? poll.data : canceled ?? first;
  const active = ACTIVE_EVAL.includes(latest.status);
  if (active !== live) setLive(active);
  const settled = useRef(false);
  useEffect(() => {
    if (!active && !settled.current) { settled.current = true; onChanged(); }
  }, [active, onChanged]);

  async function cancel() {
    setStopping(true);
    try {
      setCanceled(await send<EvalRunRecord>("POST", `/api/docintel/eval/runs/${encodeURIComponent(first.id)}/cancel`));
      toast.info("Canceling the evaluation run");
    } finally { setStopping(false); }
  }

  return (
    <div className="flex flex-col gap-4" aria-live="polite">
      <div className="flex flex-wrap items-center gap-3">
        <StatusChip status={latest.status} />
        {active ? <EvalProgressBar run={latest} /> : latest.status === "succeeded" && <GateChip gate={latest.gate} status={latest.status} />}
        <span className="min-w-0 flex-1 truncate text-[var(--muted)]">{latest.name || first.id}</span>
      </div>
      {poll.error && active && <Notice tone="warn">The progress could not be refreshed ({poll.error}). The run continues on the server.</Notice>}
      {latest.status === "failed" && <Notice tone="err">{latest.error?.message ?? "The run failed."}</Notice>}
      {latest.status === "cancelled" && <Notice tone="info">The run was canceled. Results of the documents already scored are kept.</Notice>}
      <div className="flex flex-wrap items-center gap-2">
        {active && <Button variant="danger" icon={<Square />} loading={stopping} onClick={cancel}>Cancel run</Button>}
        {!active && latest.status !== "failed" && (
          <Button variant="primary" iconRight={<ArrowRight />} href={projectHref(set.project_id, "evaluation", set.id, "runs", first.id)}>Open results</Button>
        )}
      </div>
    </div>
  );
}

/** Starts an evaluation run of a set. Every option overrides what the set itself says for this run only, so one set compares models, engines and versions. */
export function RunEvalDialog({ set, onClose, onChanged }: { set: EvalSetRecord; onClose: () => void; onChanged: () => void }) {
  const meta = useFetch<DocMeta>("/api/docintel/meta");
  const [name, setName] = useState("");
  const [schemaRef, setSchemaRef] = useState<ConfigRef | null>(null);
  const [taxonomyRef, setTaxonomyRef] = useState<ConfigRef | null>(null);
  const [extractEngine, setExtractEngine] = useState<ExtractOptions["engine"]>("auto");
  const [extractModel, setExtractModel] = useState("");
  const [classifyEngine, setClassifyEngine] = useState("");
  const [sample, setSample] = useState("");
  const [mlflow, setMlflow] = useState(true);
  const [busy, setBusy] = useState(false);
  const [started, setStarted] = useState<EvalRunRecord | null>(null);

  const effectiveSchema = schemaRef ?? set.schema_ref;
  const effectiveTaxonomy = taxonomyRef ?? set.taxonomy_ref;
  const sampleNumber = sample.trim() === "" ? null : Number(sample);
  const sampleBad = sampleNumber !== null && (!Number.isInteger(sampleNumber) || sampleNumber < 1);
  const usesModel = extractEngine !== "rules";
  const chat = meta.data?.models.chat ?? [];
  const valid = !!(effectiveSchema || effectiveTaxonomy) && !sampleBad && set.example_count > 0;

  async function start() {
    setBusy(true);
    try {
      const extract: Partial<ExtractOptions> = { ...(extractEngine !== "auto" ? { engine: extractEngine } : {}), ...(usesModel && extractModel ? { model: extractModel } : {}) };
      const classify: Partial<ClassifyOptions> = classifyEngine ? { engine: classifyEngine as ClassifyOptions["engine"] } : {};
      const run = await send<EvalRunRecord>("POST", `/api/docintel/eval/sets/${encodeURIComponent(set.id)}/runs`, {
        name: name.trim(), schema_ref: cleanRef(schemaRef), taxonomy_ref: cleanRef(taxonomyRef), log_to_mlflow: mlflow,
        ...(Object.keys(extract).length ? { extract } : {}), ...(Object.keys(classify).length ? { classify } : {}), ...(sampleNumber !== null ? { sample: sampleNumber } : {}),
      });
      toast.success("Evaluation run started");
      setStarted(run);
      onChanged();
    } catch { setBusy(false); }
  }

  if (started) {
    return (
      <Dialog title="Evaluation run" width={560} onClose={onClose} description={set.name}
        footer={<Button onClick={onClose}>Close</Button>}>
        <Following first={started} set={set} onChanged={onChanged} />
      </Dialog>
    );
  }

  return (
    <Dialog title="Run evaluation" width={680} onClose={() => { if (!busy) onClose(); }}
      description={`Scores ${set.example_count} example${set.example_count === 1 ? "" : "s"} of ${set.name}. The run is recorded with the versions it used.`}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" icon={<Play />} loading={busy} disabled={!valid} onClick={start}>Run evaluation</Button></>}>
      <form className="flex flex-col gap-4" onSubmit={(e) => { e.preventDefault(); if (valid && !busy) void start(); }}>
        {set.example_count === 0 && <Notice tone="warn">This set has no examples yet. Add examples before running it.</Notice>}
        {!effectiveSchema && !effectiveTaxonomy && set.example_count > 0 && <Notice tone="warn">This set names neither a schema nor a taxonomy. Choose at least one below.</Notice>}
        <Field label="Run name" hint="Optional. Helps you recognize the run in the list and in comparisons."><Input value={name} onChange={(e) => setName(e.target.value)} maxLength={120} placeholder="For example: new prompt, gpt-small" autoFocus /></Field>
        <div className="grid gap-4 md:grid-cols-2">
          <ConfigRefPicker kind="schema" projectId={set.project_id} value={schemaRef} onChange={setSchemaRef} noneLabel={set.schema_ref ? "The set's schema" : "No schema"} hint="Pick another schema or version to compare it." />
          <ConfigRefPicker kind="taxonomy" projectId={set.project_id} value={taxonomyRef} onChange={setTaxonomyRef} noneLabel={set.taxonomy_ref ? "The set's taxonomy" : "No taxonomy"} hint="Pick another taxonomy or version to compare it." />
        </div>
        <div className="grid gap-4 md:grid-cols-2">
          <div className="flex flex-col gap-1">
            <span className="font-medium">Extraction engine</span>
            <Select aria-label="Extraction engine" value={extractEngine} onChange={setExtractEngine} options={EXTRACT_ENGINES} className="w-full" />
          </div>
          <div className="flex flex-col gap-1">
            <span className="font-medium">Extraction model</span>
            <Select aria-label="Extraction model" value={extractModel} onChange={setExtractModel} disabled={!usesModel || chat.length === 0} className="w-full"
              options={[{ value: "", label: "Default for Document Intelligence" }, ...chat.map((m) => ({ value: m, label: m }))]} />
            {meta.data && chat.length === 0 && <span className="text-[12px] text-[var(--muted)]">{meta.data.models.chat_error ?? "No model is available."} Rules still run.</span>}
          </div>
          <div className="flex flex-col gap-1">
            <span className="font-medium">Classification engine</span>
            <Select aria-label="Classification engine" value={classifyEngine} onChange={setClassifyEngine} options={CLASSIFY_ENGINES} className="w-full" />
          </div>
          <Field label="Sample size" error={sampleBad ? "Enter a whole number of at least 1" : undefined} hint="Score only the first n examples. Leave empty for all.">
            <Input type="number" inputMode="numeric" min={1} step={1} value={sample} invalid={sampleBad} onChange={(e) => setSample(e.target.value)} placeholder="All examples" />
          </Field>
        </div>
        <Toggle checked={mlflow} onChange={setMlflow} label="Log to MLflow" hint="Records the metrics and versions as a run in the project's experiment." />
      </form>
    </Dialog>
  );
}
