// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { X } from "lucide-react";
import { IconButton } from "@/components/shell";
import { useStored } from "./storage";

/** Our own drawing of a trace: nested calls with a waterfall of timings. */
function TraceIllustration() {
  const rows = [
    { depth: 0, w: 54, label: "agent" },
    { depth: 1, w: 40, label: "retrieve" },
    { depth: 1, w: 46, label: "generate" },
    { depth: 2, w: 28, label: "llm.call" },
  ];
  return (
    <svg width={200} height={112} viewBox="0 0 200 112" role="img" aria-label="A trace with nested spans" className="shrink-0 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] max-md:hidden">
      {rows.map((r, i) => (
        <g key={r.label} transform={`translate(14 ${14 + i * 22})`}>
          <rect x={r.depth * 12} y={0} width={r.w + 34} height={16} rx={3} fill="var(--bg)" stroke="var(--border)" />
          <circle cx={r.depth * 12 + 9} cy={8} r={3} fill={i === 0 ? "var(--accent-2)" : "var(--accent-3)"} />
          <text x={r.depth * 12 + 17} y={11.5} fontSize={9} fill="var(--text)">{r.label}</text>
          <rect x={112 + r.depth * 8} y={5} width={r.w - r.depth * 4} height={6} rx={2} fill={i % 2 === 0 ? "var(--accent)" : "var(--accent-2)"} opacity={0.8 - r.depth * 0.14} />
        </g>
      ))}
    </svg>
  );
}

/** Dismissible promo card at the top of the experiments list. The dismissal is remembered in this browser. */
export function ExperimentBanner() {
  const [dismissed, setDismissed] = useStored<boolean>("ml.experiments.banner.dismissed");
  if (dismissed) return null;
  return (
    <section className="relative mb-4 flex items-center gap-4 overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--panel)] p-4 shadow-[var(--shadow-card)] before:pointer-events-none before:absolute before:inset-0 before:bg-[radial-gradient(520px_200px_at_8%_0%,var(--accent-2-bg),transparent_70%),radial-gradient(420px_200px_at_100%_100%,var(--accent-bg),transparent_70%)]">
      <TraceIllustration />
      <div className="relative min-w-0 flex-1 pr-8">
        <h3 className="text-[18px] font-semibold leading-6 tracking-[-0.01em]">Build better agents with MLflow</h3>
        <div className="mt-0.5 text-[var(--muted)]">Use MLflow Tracing and Evaluation to understand, improve, and monitor your agents.</div>
      </div>
      <IconButton label="Dismiss" icon={<X />} size="sm" onClick={() => setDismissed(true)} className="absolute right-3 top-3" />
    </section>
  );
}
