// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useMemo, useState } from "react";
import { EllipsisVertical, FlaskConical, GitCompare, Plus, Square } from "lucide-react";
import { api } from "@/app/lib";
import { Button, EmptyState, IconButton, Menu, Select, Table, toast } from "@/components/shell";
import { useFetch } from "@/components/admin/ui";
import { ConfirmDialog, ErrorBox } from "@/components/ml/ui";
import { fmtAgo, fmtMs } from "@/components/ai/gateway/ui";
import { usePoll } from "../search/usePoll";
import NewRunDialog from "./NewRunDialog";
import { useHasPermission } from "@/components/auth/session";
import type { AgentsStatus, EvalRun, EvalSetSummary } from "./types";
import { RunProgress, RunStatusBadge, SectionHeader, TargetLabel, fmtPct, fmtScore } from "./ui";

const EVAL_DENIED = "Starting an evaluation needs the code.execute permission: ask a workspace administrator to add it to your role.";

const MAX_COMPARE = 3;

/** Runs list. With `fixedSetId` (the set detail page) it shows only that set's runs and hides the set filter. */
export default function RunsSection({ status, fixedSetId }: { status: AgentsStatus | null; fixedSetId?: string }) {
  const router = useRouter();
  const runs = usePoll<{ items: EvalRun[] }>("/api/evals/runs", 2000, (d) => d.items.some((r) => r.status === "running"));
  const sets = useFetch<{ items: EvalSetSummary[] }>(fixedSetId ? null : "/api/evals/sets");
  const [setFilter, setSetFilter] = useState("");
  const [targetFilter, setTargetFilter] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const [creating, setCreating] = useState(false);
  const canRun = useHasPermission("code.execute");
  const [deleting, setDeleting] = useState<EvalRun | null>(null);

  const all = useMemo(() => (runs.data?.items ?? []).filter((r) => !fixedSetId || r.set_id === fixedSetId), [runs.data, fixedSetId]);
  const targets = useMemo(() => [...new Set(all.map((r) => r.target.name))].sort(), [all]);
  const rows = all.filter((r) => (!setFilter || r.set_id === setFilter) && (!targetFilter || r.target.name === targetFilter));
  const href = (r: EvalRun) => `/ai-gateway/evals/runs/${encodeURIComponent(r.id)}`;

  const toggle = (id: string) => setSelected((s) => (s.includes(id) ? s.filter((x) => x !== id) : s.length < MAX_COMPARE ? [...s, id] : s));

  async function stop(r: EvalRun) {
    try { await api(`/api/evals/runs/${encodeURIComponent(r.id)}/stop`, { method: "POST" }); toast.success("Run stopped"); runs.reload(); } catch (e) { toast.error(e); }
  }

  return (
    <section>
      <SectionHeader icon={<FlaskConical />} hue="blue" title="Runs" description="Each run answers every row with the target, then a judge model scores the answers. Results are also logged to MLflow." />
      <div className="mb-3 flex flex-wrap items-center gap-2">
        {!fixedSetId && (
          <Select value={setFilter} onChange={setSetFilter} aria-label="Filter by eval set" className="w-[200px]"
            options={[{ value: "", label: "All eval sets" }, ...(sets.data?.items ?? []).map((s) => ({ value: s.id, label: s.name }))]} />
        )}
        <Select value={targetFilter} onChange={setTargetFilter} aria-label="Filter by target" className="w-[200px]"
          options={[{ value: "", label: "All targets" }, ...targets.map((t) => ({ value: t, label: t }))]} />
        <span className="ml-auto text-[var(--muted)]">{selected.length > 0 ? `${selected.length} selected` : "Select 2 or 3 runs to compare"}</span>
        <Button icon={<GitCompare />} disabled={selected.length < 2} onClick={() => router.push(`/ai-gateway/evals/compare?runs=${selected.map(encodeURIComponent).join(",")}`)}>Compare</Button>
        <Button variant="primary" icon={<Plus />} disabled={!status?.chat_ready || !canRun} title={!canRun ? EVAL_DENIED : status && !status.chat_ready ? "Add a chat model in the AI Gateway first" : undefined} onClick={() => setCreating(true)}>New run</Button>
      </div>
      {runs.error && <ErrorBox>{runs.error}</ErrorBox>}
      <Table
        rows={rows} rowKey={(r) => r.id} onRowClick={(r) => router.push(href(r))} loading={!runs.data && !runs.error}
          columns={[
            { key: "sel", header: <span className="sr-only">Select for compare</span>, width: "36px", cell: (r) => (
              <input type="checkbox" className="size-4 accent-[var(--accent)]" aria-label={`Compare ${r.name}`} checked={selected.includes(r.id)}
                disabled={!selected.includes(r.id) && selected.length >= MAX_COMPARE} onClick={(e) => e.stopPropagation()} onChange={() => toggle(r.id)} />
            ) },
            { key: "name", header: "Run", width: "17%", cell: (r) => <Link href={href(r)} onClick={(e) => e.stopPropagation()} className="font-medium text-[var(--link)] hover:underline" title={r.name}>{r.name}</Link> },
            { key: "set", header: "Eval set", width: "13%", cell: (r) => <span title={r.set_name}>{r.set_name}</span> },
            { key: "target", header: "Target", width: "16%", cell: (r) => <TargetLabel target={r.target} /> },
            { key: "status", header: "Status", width: "19%", cell: (r) => <span className="flex items-center gap-2"><RunStatusBadge status={r.status} />{r.status === "running" && <RunProgress run={r} />}</span> },
            { key: "score", header: "Mean score", width: "8%", align: "right", cell: (r) => fmtScore(r.summary.mean_score) },
            { key: "pass", header: "Pass rate", width: "7%", align: "right", cell: (r) => fmtPct(r.summary.pass_rate) },
            { key: "lat", header: "Avg latency", width: "8%", align: "right", cell: (r) => fmtMs(r.summary.avg_latency_ms) },
            { key: "started", header: "Started", width: "10%", cell: (r) => <span title={r.started_at}>{fmtAgo(r.started_at)}</span> },
            { key: "menu", header: <span className="sr-only">Actions</span>, width: "40px", cell: (r) => (
              <span onClick={(e) => e.stopPropagation()}>
                <Menu align="end" trigger={<IconButton label={`Actions for ${r.name}`} size="sm" icon={<EllipsisVertical />} />} items={[
                  { label: "Open", href: href(r) },
                  ...(r.status === "running" ? [{ label: "Stop", icon: <Square />, onSelect: () => stop(r) }] : []),
                  { type: "separator" as const },
                  { label: "Delete", danger: true, onSelect: () => setDeleting(r) },
                ]} />
              </span>
            ) },
          ]}
          empty={all.length > 0
            ? <EmptyState art="search" compact title="No runs match these filters" />
            : <EmptyState art="chart" compact title="No runs yet" description="Start a run to score an agent or a model against an eval set." />}
        />
      {creating && status && (
        <NewRunDialog status={status} presetSetId={fixedSetId} onClose={() => setCreating(false)} onCreated={(r) => router.push(href(r))} />
      )}
      {deleting && (
        <ConfirmDialog title="Delete run" confirmLabel="Delete" onCancel={() => setDeleting(null)}
          message={<>Delete run <strong>{deleting.name}</strong> and its results?</>}
          onConfirm={async () => {
            await api(`/api/evals/runs/${encodeURIComponent(deleting.id)}`, { method: "DELETE" });
            setSelected((s) => s.filter((x) => x !== deleting.id));
            setDeleting(null);
            toast.success("Run deleted");
            runs.reload();
          }} />
      )}
    </section>
  );
}
