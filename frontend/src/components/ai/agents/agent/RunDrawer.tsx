// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useEffect, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { Download, X } from "lucide-react";
import { Badge, IconButton, Skeleton } from "@/components/shell";
import { downloadAiContent } from "@/components/export";
import LockedContent from "@/components/ai-governance/LockedContent";
import { ErrorBox, useFetch } from "@/components/ml/ui";
import { fmtDate, fmtMs } from "../../gateway/ui";
import ToolCard, { Pre } from "./ToolCard";
import { fmtCost, fmtTokens, jsonText, modelLabel, statusLabel, statusTone, traceHref } from "./config";
import type { RunDetail, Step } from "./types";

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="min-w-0">
      <div className="text-[12px] text-[var(--muted)]">{label}</div>
      <div className="truncate">{children}</div>
    </div>
  );
}

function ModelStep({ step }: { step: Step }) {
  return (
    <div className="rounded-lg border border-[var(--line)] bg-[var(--surface-2)] p-3">
      <div className="flex items-center gap-2">
        <span className="font-semibold">Model request</span>
        <span className="ml-auto text-[12px] text-[var(--muted)]">
          {fmtTokens(step.input_tokens ?? 0)} in · {fmtTokens(step.output_tokens ?? 0)} out · {fmtMs(step.duration_ms)}
        </span>
      </div>
      {step.text ? <div className="mt-2"><Pre>{step.text}</Pre></div> : <div className="mt-1 text-[12px] text-[var(--muted)]">No text, the model asked for tools.</div>}
    </div>
  );
}

/** A step whose content is sealed: the kind and timing stay, the content does not. */
function StepLocked({ step }: { step: Step }) {
  return (
    <div className="rounded-lg border border-[var(--line)] bg-[var(--surface-2)] p-3">
      <div className="mb-2 text-[12px] text-[var(--muted)]">{step.kind === "model" ? "Model request" : step.tool ?? "Tool call"} · {fmtMs(step.duration_ms)}</div>
      <LockedContent />
    </div>
  );
}

/** Side drawer with one run: summary, input, answer and the step timeline of model requests and tool calls. */
export default function RunDrawer({ runId, onClose }: { runId: string; onClose: () => void }) {
  const { data: run, error, erased } = useFetch<RunDetail>(`/api/agents/runs/${encodeURIComponent(runId)}`);
  const locked = !!run?.content_locked;
  useEffect(() => {
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  }, [onClose]);

  if (typeof document === "undefined") return null;
  return createPortal(
    <div className="ls-fade fixed inset-0 z-[70] flex justify-end bg-[var(--overlay)] backdrop-blur-[4px]" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <aside role="dialog" aria-label="Run details" className="flex h-full w-[760px] max-w-full flex-col gap-4 border-l border-[var(--line-strong)] bg-[var(--bg)] p-4 shadow-[var(--shadow-menu)]">
        <div className="flex items-center justify-between">
          <h2 className="text-[18px] font-semibold leading-7 tracking-tight">Run details</h2>
          <span className="flex items-center gap-1">
            <IconButton label="Export run as JSON" icon={<Download />} disabled={!run || locked} onClick={() => { void downloadAiContent(`/api/agents/runs/${encodeURIComponent(runId)}/export`, `run-${runId}.json`); }} />
            <IconButton label="Close" icon={<X />} onClick={onClose} />
          </span>
        </div>
        <div className="min-h-0 flex-1 overflow-auto">
          {erased ? <LockedContent erased /> : error && <ErrorBox>{error}</ErrorBox>}
          {!run && !error && <div className="space-y-3" role="status" aria-label="Loading"><Skeleton className="h-16 w-full rounded-lg" /><Skeleton className="h-32 w-full rounded-lg" /></div>}
          {run && (
            <div className="flex flex-col gap-5">
              <div className="grid grid-cols-3 gap-4">
                <Fact label="Status"><Badge tone={statusTone(run.status)}>{statusLabel(run.status)}</Badge></Fact>
                <Fact label="Source">{run.source}</Fact>
                <Fact label="Version">v{run.version}</Fact>
                <Fact label="Model">{modelLabel(run.model)}</Fact>
                <Fact label="Started">{fmtDate(run.started_at)}</Fact>
                <Fact label="Duration">{fmtMs(run.duration_ms)}</Fact>
                <Fact label="Tokens">{fmtTokens(run.input_tokens)} in · {fmtTokens(run.output_tokens)} out</Fact>
                <Fact label="Model requests">{run.requests}</Fact>
                <Fact label="Cost">{fmtCost(run.cost)}</Fact>
              </div>
              {run.experiment_id && <Link href={traceHref(run.experiment_id)} className="text-[var(--link)] hover:underline">Open the MLflow trace{run.trace_id ? ` (${run.trace_id})` : ""}</Link>}
              {locked && <LockedContent />}
              {run.error && <ErrorBox>{run.error}</ErrorBox>}
              {!locked && <section>
                <h3 className="mb-1 font-semibold">Input</h3>
                <Pre>{run.input ?? ""}</Pre>
              </section>}
              {!locked && <section>
                <h3 className="mb-1 font-semibold">Answer</h3>
                {run.output === null || run.output === undefined ? (run.output_text ? <Pre maxHeight={360}>{run.output_text}</Pre> : <div className="text-[var(--muted)]">This run produced no answer.</div>)
                  : <Pre maxHeight={360}>{jsonText(run.output)}</Pre>}
              </section>}
              <section>
                <h3 className="mb-2 font-semibold">Steps</h3>
                {run.steps.length === 0 ? <div className="text-[var(--muted)]">No steps were recorded.</div> : (
                  <ol className="flex flex-col gap-2">
                    {[...run.steps].sort((a, b) => a.index - b.index).map((s) => (
                      <li key={s.index} className="flex gap-3">
                        <span className="mt-2 w-5 shrink-0 text-right text-[12px] text-[var(--muted)]">{s.index + 1}</span>
                        <div className="min-w-0 flex-1">
                          {s.content_locked ? <StepLocked step={s} /> : s.kind === "model" ? <ModelStep step={s} /> : (
                            <ToolCard tool={s.tool ?? "tool"} kind={s.tool_kind} source={s.source} args={s.args} result={s.result} error={s.error} durationMs={s.duration_ms} />
                          )}
                        </div>
                      </li>
                    ))}
                  </ol>
                )}
              </section>
            </div>
          )}
        </div>
      </aside>
    </div>,
    document.body,
  );
}
