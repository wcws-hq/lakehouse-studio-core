// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import { Plus, Trash2 } from "lucide-react";
import { Badge, Button, EmptyState, IconButton, Table, Tooltip, toast, type Column } from "@/components/shell";
import { LearnMore } from "@/components/help/LearnMore";
import { ConfirmDialog } from "@/components/ml/ui";
import { send, useDocAccess, useFetch } from "../api";
import { projectHref, useProjectCtx } from "../ProjectShell";
import { Card, LoadError, StatusChip, whenShort } from "../ui";
import type { EvalRunRecord, EvalSetRecord, Page } from "../types";
import { CreateEvalSetDialog } from "./CreateEvalSetDialog";
import { GateChip, thresholdSummary } from "./shared";

/** Newest run of a set: status, gate and when. Fetched per row so a slow set never holds up the list. */
function LatestRun({ setId }: { setId: string }) {
  const runs = useFetch<Page<EvalRunRecord>>(`/api/docintel/eval/sets/${encodeURIComponent(setId)}/runs?limit=1`);
  if (runs.error) return <span className="text-[12px] text-[var(--err)]" title={runs.error}>Unavailable</span>;
  if (!runs.data) return <span className="text-[var(--faint)]">...</span>;
  const run = runs.data.items[0];
  if (!run) return <span className="text-[var(--muted)]">Never run</span>;
  return (
    <span className="flex min-w-0 flex-wrap items-center gap-1.5">
      <StatusChip status={run.status} />
      {run.status === "succeeded" && <GateChip gate={run.gate} status={run.status} />}
      <span className="truncate text-[12px] text-[var(--muted)]">{whenShort(run.created_at)}</span>
    </span>
  );
}

/** The Evaluation tab of a project: evaluation sets with their gates and newest runs. */
export function EvaluationHome() {
  const { project, reload } = useProjectCtx();
  const router = useRouter();
  const access = useDocAccess();
  const sets = useFetch<Page<EvalSetRecord>>(`/api/docintel/eval/sets?project_id=${encodeURIComponent(project.id)}`);
  const [creating, setCreating] = useState(false);
  const [deleting, setDeleting] = useState<EvalSetRecord | null>(null);
  const open = (id: string) => router.push(projectHref(project.id, "evaluation", id));

  const columns = useMemo<Column<EvalSetRecord>[]>(() => [
    { key: "name", header: "Name", width: "26%", cell: (s) => (
      <><div className="truncate font-medium" title={s.name}>{s.name}</div><div className="truncate text-[12px] text-[var(--muted)]" title={s.description}>{s.description || "No description"}</div></>
    ) },
    { key: "examples", header: "Examples", width: "96px", align: "right", cell: (s) => s.example_count.toLocaleString() },
    { key: "source", header: "Fed by", width: "130px", cell: (s) => (s.auto
      ? <Tooltip label="Review corrections are added to this set as examples"><span><Badge tone="info" dot>Review corrections</Badge></span></Tooltip>
      : <span className="text-[var(--muted)]">Manual</span>) },
    { key: "gate", header: "Gate", cell: (s) => {
      const parts = thresholdSummary(s.thresholds);
      return parts.length ? <span className="block truncate text-[12px]" title={parts.join(", ")}>{parts.join(", ")}</span> : <span className="text-[var(--muted)]">No thresholds</span>;
    } },
    { key: "latest", header: "Latest run", width: "270px", cell: (s) => <LatestRun setId={s.id} /> },
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "56px", align: "right", cell: (s) => (
      <IconButton label={`Delete ${s.name}`} icon={<Trash2 />} size="sm" disabled={!access?.manage} onClick={(e) => { e.stopPropagation(); setDeleting(s); }} />
    ) },
  ], [access?.manage]);

  const rows = sets.data?.items ?? [];
  const noneYet = !!sets.data && rows.length === 0;
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <p className="min-w-0 flex-1 text-[var(--muted)]">Measure schemas, taxonomies and models against documents with known answers, and gate changes on the result.</p>
        <LearnMore doc="docintel" anchor="evaluation" />
        <Button variant="primary" icon={<Plus />} disabled={!access?.manage} title={access && !access.manage ? "Your role cannot create evaluation sets" : undefined} onClick={() => setCreating(true)}>New evaluation set</Button>
      </div>
      {sets.error ? <LoadError title="The evaluation sets could not be loaded" message={sets.error} onRetry={sets.reload} />
        : noneYet ? (
          <EmptyState art="chart" title="No evaluation sets yet"
            description="An evaluation set holds documents with the answers you expect. Create one, add examples (or let review corrections fill it), then run it to see accuracy, calibration and latency."
            action={access?.manage ? <Button variant="primary" icon={<Plus />} onClick={() => setCreating(true)}>New evaluation set</Button> : undefined} />
        ) : (
          <Card flush>
            <Table columns={columns} rows={rows} rowKey={(s) => s.id} onRowClick={(s) => open(s.id)} loading={!sets.data} minWidth={860} />
          </Card>
        )}
      {creating && (
        <CreateEvalSetDialog projectId={project.id} onClose={() => setCreating(false)} onCreated={(made) => { setCreating(false); reload(); open(made.id); }} />
      )}
      {deleting && (
        <ConfirmDialog title="Delete evaluation set" confirmLabel="Delete"
          message={<>Delete <strong>{deleting.name}</strong> with its {deleting.example_count} examples and all of its runs? This cannot be undone.</>}
          onCancel={() => setDeleting(null)}
          onConfirm={async () => {
            await send("DELETE", `/api/docintel/eval/sets/${encodeURIComponent(deleting.id)}`);
            toast.success(`Deleted ${deleting.name}`);
            setDeleting(null);
            sets.reload();
          }} />
      )}
    </div>
  );
}
