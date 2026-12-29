// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import type { ReactNode } from "react";
import { TriangleAlert } from "lucide-react";
import { Badge, IconTile, type BadgeTone, type Hue } from "@/components/shell";
import type { AgentsStatus, EvalRun, RunStatus } from "./types";

/** Title row of an evals section: tinted icon, title, one line description and the section's actions on the right. */
export function SectionHeader({ icon, hue, title, description, actions }: { icon: ReactNode; hue: Hue; title: string; description: string; actions?: ReactNode }) {
  return (
    <div className="mb-3 flex flex-wrap items-center gap-3">
      <IconTile icon={icon} hue={hue} size="md" />
      <div className="min-w-0 flex-1">
        <h2 className="text-[16px] font-semibold leading-6">{title}</h2>
        <p className="text-[var(--muted)]">{description}</p>
      </div>
      {actions && <div className="flex shrink-0 items-center gap-2">{actions}</div>}
    </div>
  );
}

/** Header cell of the hand-built expandable result tables (rows that open a detail row cannot use the shell Table). */
export const TH = "sticky top-0 z-[1] h-[var(--row-h)] whitespace-nowrap border-b border-[var(--line)] bg-[var(--bg)] px-3 text-left text-[12px] font-semibold tracking-wide text-[var(--muted)]";

const STATUS: Record<RunStatus, { label: string; tone: BadgeTone }> = {
  running: { label: "Running", tone: "info" }, done: { label: "Done", tone: "ok" }, error: { label: "Failed", tone: "err" }, stopped: { label: "Stopped", tone: "neutral" },
};

export function RunStatusBadge({ status }: { status: RunStatus }) {
  return <Badge tone={STATUS[status].tone} dot>{STATUS[status].label}</Badge>;
}

export function RunProgress({ run }: { run: EvalRun }) {
  const { done, total } = run.progress;
  const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0;
  return (
    <span className="flex items-center gap-2">
      <span role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct} className="h-1.5 w-20 overflow-hidden rounded-full bg-[var(--surface-4)]">
        <span className="block h-full rounded-full bg-[image:var(--grad-primary)] transition-[width]" style={{ width: `${pct}%` }} />
      </span>
      <span className="text-[12px] text-[var(--muted)]">{done} / {total}</span>
    </span>
  );
}

/** Judge scores run from 1 to 5; 4 and above counts as a pass. */
export function ScoreBadge({ score }: { score: number | null }) {
  if (score === null) return <span className="text-[var(--muted)]">-</span>;
  return <Badge tone={score >= 4 ? "ok" : score >= 3 ? "warn" : "err"}>{Number.isInteger(score) ? score : score.toFixed(1)}</Badge>;
}

export function PassBadge({ passed }: { passed: boolean | null }) {
  if (passed === null) return <span className="text-[var(--muted)]">-</span>;
  return passed ? <Badge tone="ok">Pass</Badge> : <Badge tone="err">Fail</Badge>;
}

export const fmtScore = (n: number | null) => (n === null ? "-" : n.toFixed(2));
export const fmtPct = (n: number | null) => (n === null ? "-" : `${Math.round(n * 100)}%`);

export function TargetLabel({ target }: { target: EvalRun["target"] }) {
  return <span className="flex min-w-0 items-center gap-2"><Badge tone={target.kind === "agent" ? "violet" : "cyan"}>{target.kind === "agent" ? "Agent" : "Model"}</Badge><span className="truncate" title={target.name}>{target.name}</span></span>;
}

/** Replaces run creation when the gateway has no chat model: the steps come from the API so they match this installation. */
export function ChatSetup({ status }: { status: AgentsStatus }) {
  return (
    <div role="status" className="mb-5 rounded-xl border border-[var(--accent-5-line)] bg-[var(--warn-bg)] p-4">
      <div className="flex items-center gap-2 font-semibold"><TriangleAlert size={16} className="text-[var(--warn)]" />No chat model is configured</div>
      <p className="mt-1 text-[var(--muted)]">Eval runs call a model for every row and a judge model to grade the answers, and the AI Gateway has no chat model right now. You can still prepare eval sets.</p>
      {status.setup.length > 0
        ? <ol className="mt-3 list-decimal space-y-1 pl-5">{status.setup.map((s) => <li key={s}>{s}</li>)}</ol>
        : <p className="mt-3">Add a chat model in the AI Gateway.</p>}
      <Link href="/ai-gateway" className="mt-3 inline-flex text-[var(--link)] hover:underline">Open AI Gateway</Link>
    </div>
  );
}
