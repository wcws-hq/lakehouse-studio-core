// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { Badge, Button, Dialog, Field, Input, Select, Spinner, cx, toast } from "@/components/shell";
import { api } from "@/app/lib";
import { CodeBlock, TablePicker, useFetch, useJob, type Job, type SourceTable, type TableChoice } from "@/components/ml/ui";
import { ErrorState } from "./parts";
import type { ServerStatus } from "./types";

const TASKS = [{ value: "auto", label: "Auto detect" }, { value: "regression", label: "Regression" }, { value: "classification", label: "Classification" }];

/** Configure and launch the sample training job, then follow its progress and link to the resulting run. */
export function TrainDialog({ defaultExperiment = "Sample models", onClose, onFinished }: { defaultExperiment?: string; onClose: () => void; onFinished?: () => void }) {
  const server = useFetch<ServerStatus>("/api/experiments/server");
  const algorithms = server.data?.algorithms ?? [];
  const [choice, setChoice] = useState<TableChoice>({ engine: "duckdb", schema: "main", table: "raw_orders" });
  const [table, setTable] = useState<SourceTable | null>(null);
  const [algorithm, setAlgorithm] = useState("gradient_boosting");
  const [hyper, setHyper] = useState<Record<string, string>>({});
  const [task, setTask] = useState("auto");
  const [experiment, setExperiment] = useState(defaultExperiment);
  const [runName, setRunName] = useState("");
  const [testSize, setTestSize] = useState("0.25");
  const [busy, setBusy] = useState(false);
  const [jobId, setJobId] = useState<string | null>(null);
  const { job, error: pollError } = useJob(jobId ? `/api/experiments/train/${jobId}` : null, () => onFinished?.());

  // Column choices default from the picked table and are overridden once the user edits them for that table.
  const columns = useMemo(() => table?.columns ?? [], [table]);
  const defaults = useMemo(() => {
    const names = columns.map((c) => c.name);
    const numeric = columns.filter((c) => c.kind === "float" || c.kind === "int");
    const t = names.includes("amount") ? "amount" : numeric[numeric.length - 1]?.name ?? names[names.length - 1] ?? "";
    return { table, target: t, features: names.filter((n) => n !== t && n !== "order_id").slice(0, 4) };
  }, [columns, table]);
  const [picked, setPicked] = useState<typeof defaults | null>(null);
  const { target, features } = picked?.table === table ? picked : defaults;

  const algo = algorithms.find((a) => a.id === algorithm);
  const testSizeNum = Number(testSize);
  const testSizeOk = testSizeNum > 0.05 && testSizeNum < 0.6;
  const valid = !!table && !!target && features.length > 0 && !!experiment.trim() && testSizeOk;

  function pickTarget(t: string) {
    setPicked({ table, target: t, features: features.filter((x) => x !== t) });
  }
  function setFeatures(f: string[]) {
    setPicked({ table, target, features: f });
  }

  async function submit() {
    setBusy(true);
    const hyperparameters: Record<string, string | number> = {};
    for (const h of algo?.hyperparameters ?? []) {
      const v = (hyper[`${algorithm}.${h.name}`] ?? String(h.default)).trim();
      if (v !== "") hyperparameters[h.name] = isNaN(Number(v)) ? v : Number(v);
    }
    try {
      const j = await api<Job>("/api/experiments/train", {
        method: "POST",
        body: JSON.stringify({
          engine: choice.engine, schema_name: choice.schema, table: choice.table, target, features, algorithm, task,
          experiment: experiment.trim(), run_name: runName.trim() || null, test_size: testSizeNum, hyperparameters,
        }),
      });
      setJobId(j.id);
    } catch (e) { toast.error(e); }
    setBusy(false);
  }

  if (jobId) return <Progress job={job} pollError={pollError} onClose={onClose} />;

  return (
    <Dialog title="Train sample model" description="Fit a model on a warehouse table and log it as a run." onClose={() => { if (!busy) onClose(); }} width={640} footer={<>
      <Button onClick={onClose} disabled={busy}>Cancel</Button>
      <Button variant="primary" onClick={submit} loading={busy} disabled={!valid}>Train</Button>
    </>}>
      <div className="space-y-4">
        {server.error && <ErrorState compact title="Could not read the training options" message={server.error} onRetry={server.reload} />}
        <TablePicker value={choice} onChange={setChoice} onTable={setTable} />
        {table && (
          <>
            <Field label="Target column">
              <Select className="w-full" value={target} onChange={pickTarget} options={columns.map((c) => ({ value: c.name, label: `${c.name} (${c.type})` }))} />
            </Field>
            <div>
              <div className="mb-1 flex items-center justify-between font-medium">
                <span>Feature columns</span>
                <span className="text-xs font-normal text-[var(--muted)]">{features.length} selected</span>
              </div>
              <div className="grid max-h-40 grid-cols-2 gap-x-4 gap-y-1 overflow-auto rounded-lg border border-[var(--control-border)] bg-[var(--surface-1)] p-2">
                {columns.filter((c) => c.name !== target).map((c) => (
                  <label key={c.name} className="flex min-w-0 cursor-pointer items-center gap-2">
                    <input type="checkbox" className="size-4 accent-[var(--accent)]" checked={features.includes(c.name)} onChange={(e) => setFeatures(e.target.checked ? [...features, c.name] : features.filter((f) => f !== c.name))} />
                    <span className="truncate">{c.name}</span><span className="shrink-0 text-xs text-[var(--muted)]">{c.type}</span>
                  </label>
                ))}
              </div>
            </div>
          </>
        )}
        <div className="grid grid-cols-2 gap-3">
          <Field label="Algorithm">
            <Select className="w-full" value={algorithm} onChange={setAlgorithm} options={algorithms.map((a) => ({ value: a.id, label: a.label }))} />
          </Field>
          <Field label="Task"><Select className="w-full" value={task} onChange={setTask} options={TASKS} /></Field>
        </div>
        {algo && algo.hyperparameters.length > 0 && (
          <div className={cx("grid gap-3", algo.hyperparameters.length > 2 ? "grid-cols-3" : "grid-cols-2")}>
            {algo.hyperparameters.map((h) => (
              <Field key={h.name} label={h.label}>
                <Input wrapperClassName="w-full" value={hyper[`${algorithm}.${h.name}`] ?? String(h.default)}
                  onChange={(e) => setHyper({ ...hyper, [`${algorithm}.${h.name}`]: e.target.value })} />
              </Field>
            ))}
          </div>
        )}
        <div className="grid grid-cols-3 gap-3">
          <Field label="Experiment name"><Input wrapperClassName="w-full" value={experiment} onChange={(e) => setExperiment(e.target.value)} invalid={!experiment.trim()} /></Field>
          <Field label="Run name (optional)"><Input wrapperClassName="w-full" value={runName} onChange={(e) => setRunName(e.target.value)} /></Field>
          <Field label="Test size" hint="Between 0.05 and 0.6"><Input wrapperClassName="w-full" inputMode="decimal" value={testSize} onChange={(e) => setTestSize(e.target.value)} invalid={!testSizeOk} /></Field>
        </div>
      </div>
    </Dialog>
  );
}

function Progress({ job, pollError, onClose }: { job: Job | null; pollError: string | null; onClose: () => void }) {
  const result = job?.result as { experiment_id?: string; run_id?: string } | null;
  const running = !job || job.status === "running";
  return (
    <Dialog title="Train sample model" onClose={onClose} width={640} footer={<>
      {job?.status === "succeeded" && result?.run_id && <Button variant="primary" href={`/experiments/${result.experiment_id}/runs/${result.run_id}`}>View run</Button>}
      <Button onClick={onClose}>{running ? "Close" : "Done"}</Button>
    </>}>
      <div className="space-y-3">
        {pollError && <ErrorState compact title="Lost track of the training job" message={pollError} />}
        <div className="flex items-center gap-2">
          {running ? <><Spinner /> <span>Training{job ? "" : " (starting)"}...</span></>
            : <Badge tone={job.status === "succeeded" ? "ok" : "err"} dot>{job.status === "succeeded" ? "Training finished" : "Training failed"}</Badge>}
        </div>
        {job?.status === "failed" && <ErrorState compact title="Training failed" message={job.error ?? "Training failed"} />}
        {job && <CodeBlock maxHeight={260}>{job.log || "Waiting for output..."}</CodeBlock>}
      </div>
    </Dialog>
  );
}
