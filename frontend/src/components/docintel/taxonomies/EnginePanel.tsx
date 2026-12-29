// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Fragment, useState, type ReactNode } from "react";
import Link from "next/link";
import { ArrowRight, Cpu, Route, Scale } from "lucide-react";
import { Badge, Field, Input, Skeleton, cx, type BadgeTone } from "@/components/shell";
import { Toggle } from "@/components/ingestion/parts";
import type { ConfigCtx } from "../ConfigEditorFrame";
import { projectHref, useProjectCtx } from "../ProjectShell";
import type { EngineMode, EnginePolicy, Taxonomy } from "../types";
import { Card, LoadError, fmtPct } from "../ui";
import { OptionCards, Slider } from "./controls";
import { leafPaths } from "./tree";
import { useClassifier, type ClassifierOverview } from "./model";

const WEIGHT_COLORS = ["var(--accent)", "var(--accent-2)", "var(--accent-3)", "var(--accent-4)", "var(--accent-5)"];

const MODES: { value: EngineMode; title: string; description: string }[] = [
  { value: "auto", title: "Automatic", description: "Starts with the language model. Once enough reviewed examples exist and the trained model is accurate enough, the trained model answers and the language model only steps in when it is unsure." },
  { value: "llm", title: "Language model", description: "Always asks the language model. Works from the first document, no training data needed. Costs tokens and time per document." },
  { value: "embedding", title: "Embedding similarity", description: "Compares the document with the descriptions and examples of each label using text embeddings. Fast and cheap; needs good descriptions or examples." },
  { value: "local", title: "Trained model", description: "Only the model trained from reviewed labels answers. Fast, free and private, but it needs reviewed examples first." },
  { value: "ensemble", title: "Ensemble", description: "Averages the probabilities of every available engine, weighted as set below. Smoother than any single engine, and the slowest." },
];

const ENGINE_NAMES: Record<string, string> = { llm: "Language model", embedding: "Embedding similarity", local: "Trained model" };
const STANDARD_ENGINES = ["llm", "embedding", "local"];

/** Normalized shares (sum 1) of the weights; all zero weights count as equal. */
function shares(weights: Record<string, number>, keys: string[]): Record<string, number> {
  const total = keys.reduce((s, k) => s + Math.max(0, weights[k] ?? 0), 0);
  return Object.fromEntries(keys.map((k) => [k, total > 0 ? Math.max(0, weights[k] ?? 0) / total : 1 / keys.length]));
}

/** Gives `key` the share `value` and rescales the others in proportion so the weights still add up to 1. */
function withShare(weights: Record<string, number>, keys: string[], key: string, value: number): Record<string, number> {
  const cur = shares(weights, keys);
  const others = keys.filter((k) => k !== key);
  const rest = others.reduce((s, k) => s + cur[k], 0);
  const out: Record<string, number> = { [key]: value };
  for (const k of others) out[k] = rest > 0 ? (cur[k] / rest) * (1 - value) : others.length > 0 ? (1 - value) / others.length : 0;
  const rounded = Object.fromEntries(Object.entries(out).map(([k, v]) => [k, Math.round(v * 1000) / 1000]));
  // Rounding must not move the total away from 1: the largest other engine absorbs the difference.
  const drift = 1 - Object.values(rounded).reduce((s, v) => s + v, 0);
  const absorber = [...others].sort((a, b) => rounded[b] - rounded[a])[0];
  if (absorber && Math.abs(drift) > 1e-9) rounded[absorber] = Math.max(0, Math.round((rounded[absorber] + drift) * 1000) / 1000);
  return { ...weights, ...rounded };
}

type Stage = { name: string; detail: string; tone: "active" | "idle" | "off" };
type Plan = { headline: ReactNode; stages: Stage[] };

/**
 * Which engine answers a document today, from the policy and the state of the trained model. Mirrors backend/app/docintel/classify/engine.py:
 * Automatic hands over to the trained model when an active model passes the accuracy bar, learned from at least `min_labeled` examples and knows every label;
 * otherwise the language model answers (embeddings, then the trained model, when it cannot be reached).
 */
function plan(policy: EnginePolicy, status: ClassifierOverview, leaves: string[]): Plan {
  const active = status.active;
  const cv = typeof active?.metrics.cv_accuracy === "number" ? active.metrics.cv_accuracy : null;
  const passes = active !== null && (cv === null || cv >= policy.min_cv_accuracy);
  const trainedNote = !active ? "No trained model yet" : !passes ? `Accuracy ${fmtPct(cv)} is below the required ${fmtPct(policy.min_cv_accuracy)}` : `Version ${active.version}${cv !== null ? `, accuracy ${fmtPct(cv)}` : ""}`;
  const fallback: Stage = { name: "Language model", detail: `Answers when the trained model is below ${fmtPct(policy.local_threshold)} confident`, tone: policy.llm_fallback ? "active" : "off" };

  switch (policy.mode) {
    case "llm":
      return { headline: "The language model answers every document.", stages: [{ name: "Language model", detail: "Reads the label descriptions and examples", tone: "active" }] };
    case "embedding":
      return { headline: "Embedding similarity answers every document.", stages: [{ name: "Embedding similarity", detail: "Compares the text with label descriptions and examples", tone: "active" }] };
    case "local":
      return {
        headline: passes ? "The trained model answers every document." : `The trained model cannot answer yet: ${trainedNote.toLowerCase()}. Train one in the Model tab.`,
        stages: [{ name: "Trained model", detail: trainedNote, tone: passes ? "active" : "idle" }],
      };
    case "ensemble": {
      const keys = Object.keys(policy.weights).filter((k) => (policy.weights[k] ?? 0) > 0);
      const share = shares(policy.weights, keys);
      return {
        headline: `Every ready engine answers and the results are averaged (${keys.map((k) => `${ENGINE_NAMES[k] ?? k} ${fmtPct(share[k])}`).join(", ")}). An engine that is not ready is left out and the others share its weight.`,
        stages: keys.map((k) => ({ name: ENGINE_NAMES[k] ?? k, detail: `Weight ${fmtPct(share[k])}${k === "local" ? `. ${trainedNote}` : ""}`, tone: k === "local" && !passes ? "idle" : "active" })),
      };
    }
    default: {
      const unknownLabels = active ? leaves.filter((l) => !active.labels.includes(l)) : [];
      const why = !active ? "no trained model is active yet"
        : !passes ? trainedNote.toLowerCase()
          : active.n_examples < policy.min_labeled ? `the active model learned from ${active.n_examples} reviewed examples and Automatic mode waits for ${policy.min_labeled}`
            : unknownLabels.length > 0 ? `the active model has no examples of ${unknownLabels.slice(0, 3).join(", ")}${unknownLabels.length > 3 ? " and more" : ""}` : "";
      if (why === "") {
        return { headline: policy.llm_fallback ? "The trained model answers; the language model steps in only when it is unsure." : "The trained model answers every document.", stages: [{ name: "Trained model", detail: trainedNote, tone: "active" }, ...(policy.llm_fallback ? [fallback] : [])] };
      }
      return {
        headline: `The language model answers for now: ${why}.`,
        stages: [{ name: "Language model", detail: "Answers until the trained model is ready", tone: "active" }, { name: "Trained model", detail: active && passes ? `Takes over once ${policy.min_labeled} examples and every label are covered` : trainedNote, tone: "idle" }],
      };
    }
  }
}

const STAGE_TONE: Record<Stage["tone"], { box: string; badge: BadgeTone; label: string }> = {
  active: { box: "border-[var(--accent-line)] bg-[var(--accent-bg)]", badge: "ok", label: "Answers" },
  idle: { box: "border-[var(--line)] bg-[var(--surface-1)] opacity-80", badge: "neutral", label: "Waiting" },
  off: { box: "border-dashed border-[var(--line)] bg-transparent opacity-70", badge: "neutral", label: "Off" },
};

function FlowBox({ title, detail, children, className }: { title: string; detail?: string; children?: ReactNode; className?: string }) {
  return (
    <div className={cx("flex min-w-[140px] max-w-[220px] flex-col gap-0.5 rounded-lg border px-3 py-2", className ?? "border-[var(--line)] bg-[var(--surface-1)]")}>
      <div className="flex items-center justify-between gap-2 font-medium">{title}{children}</div>
      {detail && <div className="text-[12px] leading-4 text-[var(--muted)]">{detail}</div>}
    </div>
  );
}

/** A small flow chart of the path a document takes: text, engine(s), the unknown check and the result. */
function EngineFlow({ ctx }: { ctx: ConfigCtx<Taxonomy> }) {
  const { project } = useProjectCtx();
  const status = useClassifier(ctx.record.id);
  const { engine, unknown } = ctx.body;
  if (status.error) return <LoadError compact title="The classifier status could not be read" message={status.error} onRetry={status.reload} />;
  if (!status.data) return <Skeleton className="h-[120px] rounded-lg" />;
  const p = plan(engine, status.data, leafPaths(ctx.body.labels));
  const unknownText = unknown.mode === "label" ? `Below ${fmtPct(unknown.min_confidence)}: label "${unknown.label}"` : unknown.mode === "review" ? `Below ${fmtPct(unknown.min_confidence)}: flagged for review` : `Below ${fmtPct(unknown.min_confidence)}: no label`;
  const parallel = engine.mode === "ensemble";
  return (
    <div className="flex flex-col gap-3">
      <p className="font-medium" role="status">{p.headline}</p>
      <ol className="flex flex-wrap items-center gap-2" aria-label="Classification path">
        <li><FlowBox title="Document text" detail="First pages, up to the length limit" /></li>
        <li aria-hidden className="text-[var(--muted)]"><ArrowRight size={16} /></li>
        <li>
          <div className={cx("flex gap-2", parallel ? "flex-col" : "flex-row items-center")}>
            {p.stages.map((s, i) => (
              <Fragment key={s.name}>
                {i > 0 && !parallel && <ArrowRight size={16} aria-hidden className="shrink-0 text-[var(--muted)]" />}
                <FlowBox title={s.name} detail={s.detail} className={STAGE_TONE[s.tone].box}><Badge tone={STAGE_TONE[s.tone].badge}>{STAGE_TONE[s.tone].label}</Badge></FlowBox>
              </Fragment>
            ))}
          </div>
        </li>
        <li aria-hidden className="text-[var(--muted)]"><ArrowRight size={16} /></li>
        <li><FlowBox title="Unknown check" detail={unknownText} /></li>
        <li aria-hidden className="text-[var(--muted)]"><ArrowRight size={16} /></li>
        <li><FlowBox title={ctx.body.multi_label ? "Labels" : "Label"} detail={ctx.body.multi_label ? "Every confident label, with confidences" : "The most likely label, with confidence"} /></li>
      </ol>
      <p className="text-[12px] text-[var(--muted)]">
        {status.data.training_examples} reviewed {status.data.training_examples === 1 ? "example" : "examples"} so far.{" "}
        <Link className="text-[var(--accent-text)] hover:underline" href={`${projectHref(project.id, "taxonomies", ctx.record.id)}?tab=model`}>Open the Model tab</Link> to train or inspect the model.
      </p>
    </div>
  );
}

/** Engine settings of the taxonomy: which engine decides, when the trained model takes over and how an ensemble weighs its members. */
export function EnginePanel({ ctx }: { ctx: ConfigCtx<Taxonomy> }) {
  const { body, setBody, readOnly } = ctx;
  const e = body.engine;
  const [minDraft, setMinDraft] = useState<string | null>(null); // what is typed while it is not yet a valid count; typing "12" must not become "212"
  const patch = (p: Partial<EnginePolicy>) => setBody((b) => ({ ...b, engine: { ...b.engine, ...p } }));
  const isAuto = e.mode === "auto";
  const keys = [...new Set([...STANDARD_ENGINES, ...Object.keys(e.weights)])];
  const share = shares(e.weights, keys);
  const scope = (modes: string) => <span className="text-[var(--faint)]"> Used by {modes}.</span>;

  return (
    <div className="flex flex-col gap-4">
      <Card title="Which engine answers now" icon={<Route />} hue="violet" hint="Follows your settings and the current state of the trained model.">
        <EngineFlow ctx={ctx} />
      </Card>
      <Card title="Engine" icon={<Cpu />} hue="cyan" hint="Pick how documents are classified. You can still override the engine for a single run in the Try it tab.">
        <div className="flex flex-col gap-5">
          <OptionCards label="Mode" value={e.mode} onChange={(mode) => patch({ mode })} disabled={readOnly} options={MODES} columns="md:grid-cols-2 xl:grid-cols-3" />
          <div className="grid gap-5 md:grid-cols-2">
            <Field label="Examples the model must have learned from" hint={<>Automatic mode hands over to the trained model once the active model learned from at least this many reviewed examples.{scope("Automatic")}</>}>
              <Input type="number" min={2} step={1} value={minDraft ?? String(e.min_labeled)} disabled={readOnly || !isAuto} wrapperClassName="w-32"
                onBlur={() => setMinDraft(null)}
                onChange={(ev) => { const raw = ev.target.value; setMinDraft(raw); const n = Math.round(Number(raw)); if (raw !== "" && Number.isFinite(n) && n >= 2) patch({ min_labeled: n }); }} />
            </Field>
            <Slider label="Required accuracy of the trained model" value={e.min_cv_accuracy} min={0} max={1} step={0.01} disabled={readOnly || e.mode === "llm" || e.mode === "embedding"} onChange={(v) => patch({ min_cv_accuracy: v })} format={(v) => fmtPct(v)}
              hint={<>A trained model whose cross-validated accuracy is lower than this is not used, however many examples it learned from.{scope("Automatic, Trained model, Ensemble")}</>} />
            <Slider label="Trained model confidence threshold" value={e.local_threshold} min={0} max={1} step={0.01} disabled={readOnly || !isAuto} onChange={(v) => patch({ local_threshold: v })} format={(v) => fmtPct(v)}
              hint={<>When the trained model is less confident than this on a document, the language model is asked instead.{scope("Automatic")}</>} />
            <div className="flex items-start">
              <Toggle checked={e.llm_fallback} onChange={(v) => patch({ llm_fallback: v })} disabled={readOnly || !isAuto} label="Ask the language model when unsure"
                hint={<>Turn off to always accept the trained model&apos;s answer, which keeps classification fully local and free.{scope("Automatic")}</>} />
            </div>
          </div>
        </div>
      </Card>
      <Card title="Ensemble weights" icon={<Scale />} hue="amber" hint={e.mode === "ensemble" ? "Moving one slider rescales the others so the weights always add up to 100%." : "Only used when the mode is Ensemble."}>
        <div className="flex flex-col gap-4">
          <div className="flex h-3 overflow-hidden rounded-full bg-[var(--surface-4)]" role="img" aria-label={keys.map((k) => `${ENGINE_NAMES[k] ?? k} ${fmtPct(share[k])}`).join(", ")}>
            {keys.map((k, i) => <span key={k} className="h-full" style={{ width: `${share[k] * 100}%`, background: WEIGHT_COLORS[i % WEIGHT_COLORS.length] }} />)}
          </div>
          <div className="grid gap-4 md:grid-cols-3">
            {keys.map((k) => (
              <Slider key={k} label={ENGINE_NAMES[k] ?? k} value={share[k]} min={0} max={1} step={0.01} disabled={readOnly || e.mode !== "ensemble"} format={(v) => fmtPct(v)}
                onChange={(v) => patch({ weights: withShare(e.weights, keys, k, v) })} />
            ))}
          </div>
        </div>
      </Card>
    </div>
  );
}
