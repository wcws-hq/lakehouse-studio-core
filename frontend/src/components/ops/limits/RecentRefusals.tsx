// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { RefreshCw } from "lucide-react";
import { Badge, EmptyState, IconButton, Table, type BadgeTone, type Column } from "@/components/shell";
import { fmtWhen } from "@/components/ops/dashboard/ui";
import type { LimitClass, Refusal } from "./types";

const CLASS_TONE: Record<LimitClass, BadgeTone | "violet" | "cyan"> = { auth: "violet", write: "warn", read: "cyan", heavy: "err" };

/** The latest requests the server turned away with a 429, newest first. */
export default function RecentRefusals({ recent, labels, onRefresh }: { recent: Refusal[]; labels: Record<LimitClass, string>; onRefresh: () => void }) {
  const columns: Column<Refusal>[] = [
    { key: "ts", header: "Time", width: "110px", cell: (r) => <span className="tabular-nums">{fmtWhen(r.ts)}</span> },
    { key: "who", header: "Who", width: "200px", cell: (r) => <span className="block truncate" title={r.who}>{r.who}</span> },
    { key: "class", header: "Kind", width: "120px", cell: (r) => <Badge tone={CLASS_TONE[r.class] ?? "neutral"}>{labels[r.class] ?? r.class}</Badge> },
    { key: "path", header: "Path", cell: (r) => <code className="block truncate font-mono text-[12px]" title={r.path}>{r.path}</code> },
    { key: "limit", header: "Limit", width: "120px", align: "right", cell: (r) => `${r.limit.toLocaleString()} per min` },
  ];
  return (
    <div className="mt-6">
      <div className="mb-2 flex items-center gap-2">
        <h3 className="text-[14px] font-semibold tracking-[-0.01em]">Refused recently</h3>
        <IconButton label="Refresh refused requests" size="sm" icon={<RefreshCw />} onClick={onRefresh} />
      </div>
      <Table columns={columns} rows={recent.slice(0, 20)} rowKey={(r, i) => `${r.ts}-${i}`} density="dense"
        empty={<EmptyState compact art="list" title="Nothing refused" description="No request has been turned away since this environment started." />} />
    </div>
  );
}
