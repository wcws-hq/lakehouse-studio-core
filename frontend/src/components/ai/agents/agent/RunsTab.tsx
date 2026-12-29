// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useState } from "react";
import { ChevronLeft, ChevronRight, ExternalLink, RotateCw } from "lucide-react";
import { Badge, Button, EmptyState, IconButton, Table } from "@/components/shell";
import { EncryptedLabel } from "@/components/ai-governance/LockedContent";
import { useFetch } from "@/components/ml/ui";
import { fmtDate, fmtMs } from "../../gateway/ui";
import { agentPath, fmtCost, fmtTokens, modelLabel, statusLabel, statusTone, traceHref } from "./config";
import type { RunRow } from "./types";

const PAGE = 50;

/** Every run of the agent, newest first. Clicking a row opens the run detail drawer. */
export default function RunsTab({ name, onOpenRun }: { name: string; onOpenRun: (runId: string) => void }) {
  const [page, setPage] = useState(0);
  const { data, error, reload } = useFetch<{ items: RunRow[]; total: number }>(`${agentPath(name)}/runs?limit=${PAGE}&offset=${page * PAGE}`);
  const pages = Math.max(1, Math.ceil((data?.total ?? 0) / PAGE));

  return (
    <div>
      <div className="mb-3 flex items-center gap-2">
        <span className="text-[var(--muted)]">{data ? `${data.total.toLocaleString("en-US")} run${data.total === 1 ? "" : "s"}` : ""}</span>
        <Button className="ml-auto" icon={<RotateCw />} onClick={reload}>Refresh</Button>
      </div>
      <Table
        rows={data?.items ?? []} rowKey={(r) => r.run_id} loading={!data && !error} error={error} onRowClick={(r) => onOpenRun(r.run_id)}
        columns={[
          { key: "time", header: "Time", width: "13%", cell: (r) => fmtDate(r.started_at) },
          { key: "source", header: "Source", width: "7%", cell: (r) => <Badge>{r.source}</Badge> },
          { key: "status", header: "Status", width: "9%", cell: (r) => <Badge tone={statusTone(r.status)} dot>{statusLabel(r.status)}</Badge> },
          { key: "input", header: "Input", cell: (r) => r.content_locked ? <EncryptedLabel label="Encrypted input" /> : <span title={r.input ?? ""}>{r.input}</span> },
          { key: "model", header: "Model", width: "12%", cell: (r) => <span title={r.model}>{modelLabel(r.model)}</span> },
          { key: "tokens", header: "Tokens", width: "10%", align: "right", cell: (r) => fmtTokens(r.input_tokens + r.output_tokens) },
          { key: "cost", header: "Cost", width: "7%", align: "right", cell: (r) => fmtCost(r.cost) },
          { key: "duration", header: "Duration", width: "8%", align: "right", cell: (r) => fmtMs(r.duration_ms) },
          { key: "trace", header: "Trace", width: "7%", cell: (r) => r.experiment_id
            ? <Link href={traceHref(r.experiment_id)} onClick={(e) => e.stopPropagation()} className="inline-flex items-center gap-1 text-[var(--link)] hover:underline">MLflow<ExternalLink size={12} /></Link>
            : <span className="text-[var(--muted)]">-</span> },
        ]}
        empty={<EmptyState compact title="No runs yet" description="Runs from the Run panel, the invoke endpoint and evaluations are listed here." />}
      />
      {data && data.total > PAGE && (
        <div className="flex items-center justify-end gap-2 py-3">
          <IconButton label="Previous page" icon={<ChevronLeft />} disabled={page === 0} onClick={() => setPage(page - 1)} />
          <span className="text-[var(--muted)]">Page {page + 1} of {pages}</span>
          <IconButton label="Next page" icon={<ChevronRight />} disabled={page >= pages - 1} onClick={() => setPage(page + 1)} />
        </div>
      )}
    </div>
  );
}
