// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ShieldCheck } from "lucide-react";
import { useFetch } from "@/components/admin/ui";
import { Card } from "@/components/ops/dashboard/ui";
import { Badge, type BadgeTone } from "@/components/shell";
import type { GuardStatus } from "./types";
import { fmtInt } from "./ui";

const ANALYZER: Record<string, { tone: BadgeTone; label: string }> = {
  cold: { tone: "neutral", label: "Not needed yet" },
  warming: { tone: "info", label: "Starting" },
  warm: { tone: "ok", label: "Ready" },
  failed: { tone: "err", label: "Failed" },
};

/** The guard's PII analyzer and the queue that writes decisions to the activity log. */
export default function GuardStatusCard() {
  const status = useFetch<GuardStatus>("/api/ai-governance/guard/status");
  const g = status.data;
  const a = g ? ANALYZER[g.analyzer.state] ?? { tone: "neutral" as const, label: g.analyzer.state } : null;
  return (
    <Card title="Guard status" icon={<ShieldCheck />} hue="emerald" note="The PII analyzer and the queue that records decisions." loading={!g && !status.error}>
      {status.error ? <p className="text-[var(--err)]">{status.error}</p> : g && a && (
        <div className="flex flex-col gap-2 text-[13px]">
          <p className="flex flex-wrap items-center gap-2">
            <span className="font-medium">PII analyzer</span><Badge tone={a.tone} dot>{a.label}</Badge>
            {g.analyzer.state === "warm" && g.analyzer.warm_ms !== null && <span className="text-[var(--muted)]">warmed in {fmtInt(g.analyzer.warm_ms)} ms</span>}
            {g.analyzer.state === "failed" && <span className="text-[var(--err)]">{g.analyzer.error}</span>}
          </p>
          <p>Decision queue: {fmtInt(g.queue_depth)} of {fmtInt(g.queue_max)} waiting, {fmtInt(g.written)} written, {fmtInt(g.failed)} failed to write.</p>
          <p className={g.dropped ? "text-[var(--warn)]" : "text-[var(--muted)]"}>
            Dropped: {fmtInt(g.dropped)}. A decision is dropped when the queue is full because the log cannot keep up. The call itself is still guarded, but that decision is missing from Activity.
          </p>
        </div>
      )}
    </Card>
  );
}
