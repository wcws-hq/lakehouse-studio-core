// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { Box } from "lucide-react";
import { Badge, EmptyState, IconTile, Table, type BadgeTone } from "@/components/shell";
import { linkCls, useFetch } from "@/components/ml/ui";
import { formatDate, timeAgo } from "@/components/workspace/ui";
import { ErrorState } from "./parts";
import { enc, type LoggedModelRow } from "./types";

function status(s: string): { label: string; tone: BadgeTone } {
  const t = s.replace(/^LoggedModelStatus[._]/, "").replace(/_/g, " ").toLowerCase();
  const tone: BadgeTone = t === "ready" ? "ok" : t === "failed" ? "err" : t === "pending" ? "info" : "neutral";
  return { label: t.charAt(0).toUpperCase() + t.slice(1), tone };
}

/** Models logged by the runs of this experiment (MLflow logged models), newest first. */
export function ExperimentModels({ experimentId }: { experimentId: string }) {
  const models = useFetch<{ items: LoggedModelRow[] }>(`/api/experiments/${enc(experimentId)}/models`, 15000);
  if (models.error && !models.data) return <ErrorState title="Could not load models" message={models.error} onRetry={models.reload} />;
  return (
    <div className="overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--panel)] shadow-[var(--shadow-card)]">
      <Table<LoggedModelRow>
        rows={models.data?.items ?? []} rowKey={(m) => m.model_id} loading={!models.data}
        columns={[
          { key: "name", header: "Model", width: "24%", cell: (m) => <span className="flex min-w-0 items-center gap-2.5"><IconTile icon={<Box />} hue="violet" size="xs" /><span className="truncate font-medium" title={m.name}>{m.name}</span></span> },
          { key: "id", header: "Model ID", width: "26%", cell: (m) => <span className="mono text-[12px] text-[var(--muted)]" title={m.model_id}>{m.model_id}</span> },
          { key: "created", header: "Created", width: "16%", cell: (m) => <span title={formatDate(m.created)}>{timeAgo(m.created) || "-"}</span> },
          { key: "run", header: "Source run", width: "20%", cell: (m) => (m.run_id ? <Link href={`/experiments/${experimentId}/runs/${m.run_id}`} className={linkCls}>{m.run_name || m.run_id.slice(0, 8)}</Link> : "-") },
          { key: "status", header: "Status", width: "14%", cell: (m) => { const s = status(m.status); return <Badge tone={s.tone} dot>{s.label}</Badge>; } },
        ]}
        empty={<EmptyState art="data" title="No models logged"
          description={<>Runs that call <code className="mono">mlflow.sklearn.log_model</code> (or another flavor) log a model that is listed here. Training a sample model logs one automatically.</>} />} />
    </div>
  );
}
