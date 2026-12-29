// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Eye, Play, ShieldCheck } from "lucide-react";
import { useRef, useState } from "react";
import { api } from "@/app/lib";
import { ErrorBanner, Pager, useFetch } from "@/components/admin/ui";
import TypedConfirm from "@/components/lakebase/TypedConfirm";
import { Card } from "@/components/ops/dashboard/ui";
import { Badge, Button, EmptyState, Table, toast, type BadgeTone, type Column } from "@/components/shell";
import { useAiAccess } from "../access";
import { GOV_BASE } from "../types";
import { CONFIRM_PURGE, PAGE_SIZE, type PurgeRun, type PurgeRuns, type PurgeStarted, type RetentionOverview, type RetentionScope } from "./types";
import { Notice, fmtDateTime, fmtDays, fmtInt, fmtMillis } from "./ui";

const POLL_MS = 2000;
const KIND_LABEL = { workspace: "Workspace", space: "Vyx space", agent: "Agent" } as const;
const RUN_TONE: Record<PurgeRun["status"], BadgeTone> = { running: "info", done: "ok", failed: "err" };
const RUN_LABEL: Record<PurgeRun["status"], string> = { running: "Running", done: "Done", failed: "Failed" };

const SCOPE_COLUMNS: Column<RetentionScope>[] = [
  { key: "kind", header: "Applies to", width: "200px", cell: (r) => <span className="truncate">{KIND_LABEL[r.kind]}{r.kind === "workspace" ? "" : `: ${r.name}`}</span> },
  { key: "template", header: "Template", cell: (r) => <span className="truncate">{r.template_name} v{r.template_version}</span> },
  { key: "chat", header: "Chats", width: "120px", cell: (r) => fmtDays(r.chat_days) },
  { key: "run", header: "Agent runs", width: "120px", cell: (r) => fmtDays(r.run_days) },
  { key: "trace", header: "Traces", width: "120px", cell: (r) => fmtDays(r.trace_days) },
  { key: "hold", header: "Legal hold", width: "110px", cell: (r) => (r.legal_hold ? <Badge tone="warn" dot>On hold</Badge> : <span className="text-[var(--muted)]">Off</span>) },
];

/** What one run removed (or, for a preview, would remove) per store, and what a legal hold kept. */
function RunResult({ run, stores }: { run: PurgeRun; stores: Map<string, string> }) {
  const names = [...new Set([...Object.keys(run.deleted), ...Object.keys(run.skipped_by_hold), ...Object.keys(run.errors)])];
  const verb = run.dry_run ? "Would delete" : "Deleted";
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2 text-[13px]">
        <Badge tone={RUN_TONE[run.status]} dot>{RUN_LABEL[run.status]}</Badge>
        <span>{run.dry_run ? "Preview" : "Purge"} started {fmtDateTime(run.ts)} by {run.actor}{run.duration_ms !== null ? `, took ${fmtMillis(run.duration_ms)}` : ""}.</span>
      </div>
      {run.error && <ErrorBanner>{run.error}</ErrorBanner>}
      {run.status === "done" && names.length === 0 && <p className="text-[var(--muted)]">Nothing is old enough to remove under the current retention rules.</p>}
      {names.length > 0 && (
        <Table<string> columns={[
          { key: "store", header: "Store", cell: (n) => stores.get(n) ?? n },
          { key: "deleted", header: verb, width: "140px", align: "right", cell: (n) => <span className="tnum">{fmtInt(run.deleted[n] ?? 0)}</span> },
          { key: "held", header: "Skipped by legal hold", width: "190px", align: "right", cell: (n) => <span className="tnum">{fmtInt(run.skipped_by_hold[n] ?? 0)}</span> },
          { key: "err", header: "Problem", cell: (n) => (run.errors[n] ? <span className="text-[var(--err)]">{run.errors[n]}</span> : null) },
        ]} rows={names} rowKey={(n) => n} minWidth={640} />
      )}
    </div>
  );
}

/** Retention in force, the purge schedule, a dry-run preview, a typed-confirmation purge and the run history. */
export default function RetentionTab() {
  const { canManage } = useAiAccess();
  const [page, setPage] = useState(0);
  const [previewId, setPreviewId] = useState<string | null>(null);
  const [starting, setStarting] = useState<"preview" | "purge" | null>(null);
  const [confirming, setConfirming] = useState(false);
  const inflight = useRef(false);

  const overview = useFetch<RetentionOverview>("/api/ai-governance/retention", 0);
  const running = overview.data?.running ?? null;
  const runs = useFetch<PurgeRuns>(`/api/ai-governance/retention/runs?limit=${PAGE_SIZE}&offset=${page * PAGE_SIZE}`, running || previewId ? POLL_MS : 0);
  const preview = previewId ? runs.data?.items.find((r) => r.id === previewId) ?? null : null;
  const previewPending = previewId !== null && (!preview || preview.status === "running");
  const busy = !!running || previewPending || starting !== null;
  const stores = new Map((overview.data?.stores ?? []).map((s) => [s.name, s.label]));

  async function start(dry: boolean) {
    if (inflight.current) return;
    inflight.current = true;
    setStarting(dry ? "preview" : "purge");
    try {
      const r = await api<PurgeStarted>("/api/ai-governance/retention/run", { method: "POST", body: JSON.stringify(dry ? { dry_run: true } : { dry_run: false, confirm: CONFIRM_PURGE }) });
      if (dry) setPreviewId(r.run.id);
      if (!r.started) toast.info("A purge is already running. Showing that one.");
      else if (!dry) toast.success("Purge started. It runs in the background.");
      setPage(0);
      overview.reload();
      runs.reload();
    } catch (e) {
      if (!dry) throw e; // the typed confirmation dialog shows a refused purge and stays open; a failed preview was already toasted by the api helper
    } finally {
      inflight.current = false;
      setStarting(null);
    }
  }

  const data = overview.data;
  const historyColumns: Column<PurgeRun>[] = [
    { key: "ts", header: "Started", width: "170px", cell: (r) => <span className="tnum">{fmtDateTime(r.ts)}</span> },
    { key: "kind", header: "Kind", width: "110px", cell: (r) => (r.dry_run ? "Preview" : "Purge") },
    { key: "trigger", header: "Trigger", width: "100px", cell: (r) => (r.trigger === "scheduled" ? "Scheduled" : "Manual") },
    { key: "status", header: "Status", width: "110px", cell: (r) => <Badge tone={RUN_TONE[r.status]} dot>{RUN_LABEL[r.status]}</Badge> },
    { key: "actor", header: "By", width: "120px", cell: (r) => <span className="truncate">{r.actor}</span> },
    { key: "deleted", header: "Removed", width: "100px", align: "right", cell: (r) => <span className="tnum">{r.dry_run ? "n/a" : fmtInt(r.deleted_total)}</span> },
    { key: "held", header: "Kept by hold", width: "120px", align: "right", cell: (r) => <span className="tnum">{fmtInt(r.skipped_total)}</span> },
    { key: "took", header: "Took", width: "90px", align: "right", cell: (r) => <span className="tnum">{fmtMillis(r.duration_ms)}</span> },
    { key: "err", header: "Problem", cell: (r) => <span className="truncate text-[var(--err)]">{r.error ?? Object.keys(r.errors).join(", ")}</span> },
  ];

  return (
    <div className="flex flex-col gap-4">
      {overview.error && <ErrorBanner>{overview.error}</ErrorBanner>}
      {data?.legal_hold && (
        <Notice tone="warn" title={data.workspace_hold ? "Legal hold is on for the whole workspace" : "Legal hold is on for some scopes"}>
          Content under legal hold is never purged, whatever its age, and a purge reports how much it skipped. Legal hold is a setting of the governance template, so turn it on or off in{" "}
          <a className="text-[var(--link)] hover:underline" href={`${GOV_BASE}/templates`}>Templates</a>.
        </Notice>
      )}
      <Card title="Retention in force" icon={<ShieldCheck />} hue="emerald" loading={!data && !overview.error}
        note="Days each kind of AI content is kept before the daily purge removes it. Set in the governance template that applies to each scope.">
        {data && <Table<RetentionScope> columns={SCOPE_COLUMNS} rows={data.scopes} rowKey={(r) => `${r.kind}:${r.id}`} minWidth={760} />}
      </Card>

      <Card title="Schedule and purge" icon={<Play />} hue="amber" loading={!data && !overview.error}
        note={data ? `A purge runs about every ${data.interval_hours} hours and removes content in batches of ${fmtInt(data.batch_rows)} rows.` : undefined}>
        {data && (
          <div className="flex flex-col gap-4">
            <dl className="grid gap-x-6 gap-y-1 text-[13px] sm:grid-cols-[auto_1fr]">
              <dt className="text-[var(--muted)]">Last purge</dt>
              <dd>{data.last_run ? `${fmtDateTime(data.last_run.ts)}: ${fmtInt(data.last_run.deleted_total)} removed, ${fmtInt(data.last_run.skipped_total)} kept by legal hold` : "None yet"}</dd>
              <dt className="text-[var(--muted)]">Next scheduled</dt><dd>{data.next_run_at ? fmtDateTime(data.next_run_at) : "Not planned yet"}</dd>
            </dl>
            {running && <Notice title="A purge is running">Started {fmtDateTime(running.ts)} by {running.actor}. This page updates when it finishes.</Notice>}
            {canManage ? (
              <div className="flex flex-wrap items-center gap-2">
                <Button icon={<Eye />} loading={starting === "preview" || previewPending} disabled={busy} onClick={() => void start(true)}>Preview purge</Button>
                <Button variant="danger" icon={<Play />} loading={starting === "purge" || !!running} disabled={busy} onClick={() => setConfirming(true)}>Run purge now</Button>
                <span className="text-[12px] text-[var(--muted)]">A preview counts what would go and changes nothing.</span>
              </div>
            ) : <p className="text-[12px] text-[var(--muted)]">Running a purge needs permission to manage AI governance.</p>}
            {preview && preview.status !== "running" && <RunResult run={preview} stores={stores} />}
          </div>
        )}
      </Card>

      <Card title="Run history" note="Scheduled and manual runs, newest first. Previews are listed too.">
        {runs.error && <ErrorBanner>{runs.error}</ErrorBanner>}
        <Table<PurgeRun> columns={historyColumns} rows={runs.data?.items ?? []} rowKey={(r) => r.id} loading={!runs.data && !runs.error} minWidth={980}
          empty={<EmptyState compact title="No purge has run yet" description="The first scheduled run happens within a day of starting the server. You can preview one now." />} />
        {runs.data && runs.data.total > PAGE_SIZE && <Pager page={page} pages={Math.ceil(runs.data.total / PAGE_SIZE)} onPage={setPage} total={runs.data.total} label="runs" />}
      </Card>

      {confirming && (
        <TypedConfirm title="Run purge now" expected={CONFIRM_PURGE} confirmLabel="Purge now" onClose={() => setConfirming(false)} onConfirm={() => start(false)}>
          Content older than the retention days is deleted for good: chats, agent runs and traces. Content under legal hold is skipped. Run a preview first if you are unsure what will go. This cannot be undone.
        </TypedConfirm>
      )}
    </div>
  );
}
