// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import Link from "next/link";
import { BarChart3, Brain, Database, Gauge, Play, Target } from "lucide-react";
import { Badge, Button, EmptyState, Field, Select, Table, toast, type Column } from "@/components/shell";
import { Toggle } from "@/components/ingestion/parts";
import { Segmented } from "@/components/ml/ui";
import type { ConfigCtx } from "../ConfigEditorFrame";
import { send, useDocAccess } from "../api";
import { projectHref, useProjectCtx } from "../ProjectShell";
import type { ClassifierModel, Taxonomy } from "../types";
import { Card, LoadError, Notice, PaneSkeleton, Stat, StatRow, StatRowSkeleton, fmtPct, whenShort } from "../ui";
import { DriftPanel } from "./DriftPanel";
import { QualityPanel } from "./QualityPanel";
import { TrainingExamples } from "./TrainingExamples";
import { useClassifier, type ClassifierOverview } from "./model";
import { leafPaths } from "./tree";

type Section = "overview" | "quality" | "drift" | "data";
type Algorithm = "auto" | "logreg" | "linear_svm";

const ALGORITHMS: { value: Algorithm; label: string; description: string }[] = [
  { value: "auto", label: "Automatic", description: "Trains both and keeps the one with the better cross-validated score" },
  { value: "logreg", label: "Logistic regression", description: "Probabilities come straight from the model" },
  { value: "linear_svm", label: "Linear SVM", description: "Often sharper on small, clean data sets" },
];

/** Minimum the trainer needs, from the server's own check: at least two labels with at least two reviewed examples each. */
const MIN_LABELS = 2;
const MIN_PER_LABEL = 2;

function ModelStats({ data }: { data: ClassifierOverview }) {
  const m = data.active;
  const covered = Object.keys(data.label_counts).length;
  return (
    <StatRow>
      <Stat label="Active model" icon={<Brain />} hue="violet" value={m ? `v${m.version}` : "None"} sub={m ? m.algorithm : "Not trained yet"} />
      <Stat label="Reviewed examples" icon={<Database />} hue="cyan" value={data.training_examples} sub={`${covered} ${covered === 1 ? "label" : "labels"} covered`} />
      <Stat label="Cross-validated accuracy" icon={<Target />} hue="emerald" value={fmtPct(m?.metrics.cv_accuracy, 1)} sub={m?.metrics.cv_folds ? `${m.metrics.cv_folds} folds` : undefined} />
      <Stat label="Macro F1" icon={<BarChart3 />} hue="blue" value={fmtPct(m?.metrics.cv_macro_f1, 1)} sub="Average over labels" />
      <Stat label="Calibration error" icon={<Gauge />} hue="amber" value={typeof m?.metrics.ece === "number" ? m.metrics.ece.toFixed(3) : "-"} sub="Lower is better" />
    </StatRow>
  );
}

/** Train from reviewed labels: what the trainer needs, what exists, the options and the outcome. */
function TrainCard({ ctx, data, onTrained }: { ctx: ConfigCtx<Taxonomy>; data: ClassifierOverview; onTrained: (m: ClassifierModel) => void }) {
  const { project } = useProjectCtx();
  const access = useDocAccess();
  const [algorithm, setAlgorithm] = useState<Algorithm>("auto");
  const [activate, setActivate] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<ClassifierModel | null>(null);
  const need = ctx.body.engine.min_labeled;
  const have = data.training_examples;
  const ready = Object.values(data.label_counts).filter((n) => n >= MIN_PER_LABEL).length;
  const missing = useMemo(() => leafPaths(ctx.body.labels).filter((l) => (data.label_counts[l] ?? 0) < MIN_PER_LABEL), [ctx.body.labels, data.label_counts]);
  const canTrain = ready >= MIN_LABELS;
  const review = projectHref(project.id, "review");
  const evaluation = projectHref(project.id, "evaluation");

  async function train() {
    setBusy(true);
    setError(null);
    const t = toast.loading("Training the classifier from reviewed labels...");
    try {
      const m = await send<ClassifierModel>("POST", `/api/docintel/taxonomies/${encodeURIComponent(ctx.record.id)}/train`, { algorithm, activate }, true);
      setResult(m);
      onTrained(m);
      toast.dismiss(t);
      const acc = typeof m.metrics.cv_accuracy === "number" ? ` with ${fmtPct(m.metrics.cv_accuracy, 1)} cross-validated accuracy` : "";
      toast.success(`Trained model v${m.version}${acc}`, {
        description: m.active ? "It is now the active model." : "It was not better than the active model, so it was kept but not activated.",
        action: typeof m.metrics.cv_accuracy === "number" ? { label: "Open Evaluation", href: evaluation } : undefined,
      });
    } catch (e) {
      toast.dismiss(t);
      setError((e as Error).message);
      toast.error(e);
    } finally { setBusy(false); }
  }

  return (
    <Card title="Train from reviewed labels" icon={<Brain />} hue="violet"
      hint="Corrections and confirmations in Review become training examples. The trained model learns them and answers without calling the language model.">
      <div className="flex flex-col gap-4">
        <div className="grid gap-4 md:grid-cols-2">
          <div className="flex flex-col gap-2">
            <div className="flex items-baseline justify-between"><span className="font-medium">Reviewed examples</span><span className="tabular-nums text-[var(--muted)]">{have} of {need} for Automatic mode</span></div>
            <div className="h-2 overflow-hidden rounded-full bg-[var(--surface-4)]" role="meter" aria-label="Reviewed examples" aria-valuemin={0} aria-valuemax={need} aria-valuenow={Math.min(have, need)}>
              <div className="h-full rounded-full bg-[var(--accent)]" style={{ width: `${Math.min(100, (have / Math.max(1, need)) * 100)}%` }} />
            </div>
            <p className="text-[12px] leading-5 text-[var(--muted)]">
              Training needs at least {MIN_PER_LABEL} reviewed examples for each of at least {MIN_LABELS} labels. Automatic mode hands over to the trained model once the active model learned from {need} examples or more (set in the Engine settings).
            </p>
          </div>
          <div className="flex flex-col gap-3">
            <Field label="Algorithm" hint={ALGORITHMS.find((a) => a.value === algorithm)?.description}>
              <Select value={algorithm} onChange={setAlgorithm} className="w-full" aria-label="Algorithm" options={ALGORITHMS.map((a) => ({ value: a.value, label: a.label }))} />
            </Field>
            <Toggle checked={activate} onChange={setActivate} label="Activate the new model if it is not worse" hint="The active model is the one that answers. Turn off to inspect the result first and activate it by hand." />
          </div>
        </div>
        {!canTrain && (
          <Notice tone="warn">
            <div className="font-medium">Not enough reviewed examples to train yet</div>
            <p>
              {have === 0 ? "There are no reviewed examples." : `${have} reviewed ${have === 1 ? "example exists" : "examples exist"}, but only ${ready} ${ready === 1 ? "label has" : "labels have"} ${MIN_PER_LABEL} or more.`}{" "}
              Every time a reviewer accepts or corrects a label in <Link className="text-[var(--accent-text)] underline" href={review}>Review</Link>, the document text and its label are stored here as a training example. You can also add examples by hand in the Training data section.
            </p>
          </Notice>
        )}
        {canTrain && missing.length > 0 && (
          <Notice tone="info">{missing.length} {missing.length === 1 ? "label has" : "labels have"} fewer than {MIN_PER_LABEL} reviewed examples and cannot be told apart yet: {missing.slice(0, 6).join(", ")}{missing.length > 6 ? `, and ${missing.length - 6} more` : ""}.</Notice>
        )}
        {error && <Notice tone="err">{error}</Notice>}
        {result && (
          <Notice tone={result.active ? "info" : "warn"}>
            <div className="font-medium">Version {result.version} trained on {result.n_examples} examples</div>
            <p>
              {typeof result.metrics.cv_accuracy === "number" ? `Cross-validated accuracy ${fmtPct(result.metrics.cv_accuracy, 1)}${typeof result.metrics.cv_macro_f1 === "number" ? `, macro F1 ${fmtPct(result.metrics.cv_macro_f1, 1)}` : ""}. ` : ""}
              {result.active ? "It is the active model." : "It was not better than the active model, so it is stored but not active; activate it from the versions table if you prefer it."}{" "}
              {typeof result.metrics.cv_accuracy === "number" && <Link className="text-[var(--accent-text)] underline" href={evaluation}>Measure it on an evaluation set</Link>}
            </p>
          </Notice>
        )}
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="primary" icon={<Play />} loading={busy} disabled={!access?.run || have === 0} title={access && !access.run ? "Your role cannot start training" : undefined} onClick={() => void train()}>Train model</Button>
          <span className="text-[12px] text-[var(--muted)]">Training runs on the reviewed examples of all versions of this taxonomy and takes a few seconds.</span>
        </div>
      </div>
    </Card>
  );
}

function VersionsTable({ data, taxonomyId, selected, onSelect, onChanged }: { data: ClassifierOverview; taxonomyId: string; selected: string | null; onSelect: (id: string) => void; onChanged: () => void }) {
  const access = useDocAccess();
  const [busy, setBusy] = useState<string | null>(null);
  async function activate(m: ClassifierModel) {
    setBusy(m.id);
    try {
      await send("POST", `/api/docintel/taxonomies/${encodeURIComponent(taxonomyId)}/classifier/${encodeURIComponent(m.id)}/activate`);
      toast.success(`Model v${m.version} is now active`);
      onChanged();
    } finally { setBusy(null); }
  }
  const columns: Column<ClassifierModel>[] = [
    { key: "version", header: "Version", width: "130px", cell: (m) => <span className="inline-flex items-center gap-2 font-medium">v{m.version}{m.active && <Badge tone="ok" dot>Active</Badge>}</span> },
    { key: "algorithm", header: "Algorithm", width: "130px", cell: (m) => m.algorithm || "-" },
    { key: "n", header: "Examples", width: "90px", align: "right", cell: (m) => m.n_examples },
    { key: "acc", header: "Accuracy", width: "90px", align: "right", cell: (m) => fmtPct(m.metrics.cv_accuracy, 1) },
    { key: "f1", header: "Macro F1", width: "90px", align: "right", cell: (m) => fmtPct(m.metrics.cv_macro_f1, 1) },
    { key: "ece", header: "ECE", width: "70px", align: "right", cell: (m) => (typeof m.metrics.ece === "number" ? m.metrics.ece.toFixed(3) : "-") },
    { key: "labels", header: "Labels", width: "70px", align: "right", cell: (m) => m.labels.length },
    { key: "at", header: "Trained", cell: (m) => <span title={m.created_by ? `by ${m.created_by}` : undefined}>{whenShort(m.created_at)}</span> },
    { key: "act", header: <span className="sr-only">Actions</span>, width: "100px", align: "right",
      cell: (m) => (m.active ? null : (
        <Button size="sm" loading={busy === m.id} disabled={!access?.manage} title={access && !access.manage ? "Your role cannot activate models" : undefined}
          onClick={(e) => { e.stopPropagation(); void activate(m); }}>Activate</Button>
      )) },
  ];
  return (
    <Card title="Model versions" hint="Every training run is kept. Select a row to inspect its quality; activate the version that should answer." flush>
      <Table columns={columns} rows={data.models} rowKey={(m) => m.id} onRowClick={(m) => onSelect(m.id)} selectedKey={selected} minWidth={820}
        empty={<EmptyState compact art="list" title="No trained models yet" description="Train from reviewed labels to create the first version." />} />
    </Card>
  );
}

/** The Model tab: the status of the local classifier, training, quality metrics, drift and the reviewed examples it learns from. */
export function ModelTab({ ctx }: { ctx: ConfigCtx<Taxonomy> }) {
  const id = ctx.record.id;
  const overview = useClassifier(id);
  const [section, setSection] = useState<Section>("overview");
  const [pick, setPick] = useState<string | null>(null);
  const data = overview.data;

  if (overview.error) return <LoadError title="The classifier status could not be loaded" message={overview.error} onRetry={overview.reload} />;
  if (!data) return <div className="flex flex-col gap-4"><StatRowSkeleton count={5} /><PaneSkeleton rows={6} /></div>;
  const model = data.models.find((m) => m.id === pick) ?? data.active ?? data.models[0] ?? null;

  return (
    <div className="flex flex-col gap-4">
      <ModelStats data={data} />
      <div>
        <Segmented<Section> value={section} onChange={setSection}
          options={[{ value: "overview", label: "Training" }, { value: "quality", label: "Quality" }, { value: "drift", label: "Drift" }, { value: "data", label: `Training data (${data.training_examples})` }]} />
      </div>
      {section === "overview" && (
        <>
          <TrainCard ctx={ctx} data={data} onTrained={(m) => { setPick(m.id); overview.reload(); }} />
          <VersionsTable data={data} taxonomyId={id} selected={model?.id ?? null} onSelect={(m) => { setPick(m); setSection("quality"); }} onChanged={overview.reload} />
        </>
      )}
      {section === "quality" && <QualityPanel models={data.models} model={model} onPick={setPick} labelCounts={data.label_counts} onTrain={() => setSection("overview")} />}
      {section === "drift" && <DriftPanel taxonomyId={id} />}
      {section === "data" && <TrainingExamples ctx={ctx} labelCounts={data.label_counts} onChanged={overview.reload} />}
    </div>
  );
}
