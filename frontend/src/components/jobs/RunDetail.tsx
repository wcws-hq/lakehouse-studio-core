// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { ChevronDown, EllipsisVertical, RotateCcw, Square, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, EmptyState, IconButton, IconTile, Menu, PageHeader, Table, Tabs, toast, type Column } from "@/components/shell";
import { DetailSkeleton, StatusBadge, cx, fmtDuration, fmtTime, statusOf, useFetch } from "./ui";
import { ConfirmDialog, ErrorBox, RedactedNotice, useAdaptiveFetch, useNow } from "./extra";
import { Identity } from "./RunAs";
import { RunWithParametersDialog } from "./RunNowDialog";
import { computeName } from "./computeTarget";
import { TaskCanvas, type CanvasTask } from "./TaskCanvas";
import { TaskOutput } from "./TaskOutput";
import { retryAt } from "./TaskAttempts";
import { taskTypeInfo } from "./taskTypes";
import { TASK_TYPE_LABEL, isActive, runDuration, triggerLabel, type Meta, type Run, type RunGit, type TaskRun } from "./types";

const REPAIRABLE = ["failed", "cancelled"];
type View = "graph" | "list" | "timeline";

function defaultTask(tasks: TaskRun[]) {
  return tasks.find((t) => t.status === "failed") ?? tasks.find((t) => t.status === "running") ?? tasks[0];
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-[110px_minmax(0,1fr)] items-start gap-x-2 py-1.5">
      <div className="pt-px text-[var(--muted)]">{label}</div>
      <div className="min-w-0 break-words">{children}</div>
    </div>
  );
}

function TaskTable({ run, selected, onSelect, meta, now }: { run: Run; selected: string | undefined; onSelect: (k: string) => void; meta: Meta | null; now: number }) {
  const columns: Column<TaskRun>[] = [
    { key: "task", header: "Task", width: "20%", cell: (t) => <span className="font-medium" title={t.task_key}>{t.task_key}</span> },
    { key: "type", header: "Type", width: "20%", cell: (t) => (
      <span className="inline-flex items-center gap-2"><IconTile icon={taskTypeInfo(t.type).icon} hue={taskTypeInfo(t.type).hue} size="xs" />
        <span className="min-w-0 truncate">{TASK_TYPE_LABEL[t.type]}{t.config.run_on && <span className="ml-1 text-[12px] text-[var(--muted)]">on {computeName(t.config.run_on, meta)}</span>}</span></span>) },
    { key: "status", header: "Status", width: "14%", cell: (t) => <StatusBadge status={t.status} /> },
    { key: "attempt", header: "Attempt", width: "15%", cell: (t) => (retryAt(t) != null ? <span className="text-[var(--warn)]" title="Waiting to retry">{t.attempt} of {t.retries + 1}, waiting</span> : `${t.attempt} of ${t.retries + 1}`) },
    { key: "start", header: "Start", width: "17%", cell: (t) => fmtTime(t.start_time) },
    { key: "duration", header: "Duration", width: "9%", cell: (t) => fmtDuration(runDuration(t, now)) },
    { key: "error", header: "Error", cell: (t) => <span className="text-[var(--err)]" title={t.error ?? undefined}>{t.error ?? ""}</span> },
  ];
  return (
    <div className="overflow-hidden rounded-xl border border-[var(--divider)] bg-[var(--panel)]">
      <Table<TaskRun> columns={columns} rows={run.tasks} rowKey={(t) => t.task_key} onRowClick={(t) => onSelect(t.task_key)} selectedKey={selected} />
    </div>
  );
}

/** One bar per task on a shared time axis, from the start of the run to its end (or now while it is active). */
function Timeline({ run, selected, onSelect, now }: { run: Run; selected: string | undefined; onSelect: (k: string) => void; now: number }) {
  const started = run.tasks.filter((t) => t.start_time != null);
  const t0 = Math.min(run.start_time ?? Infinity, ...started.map((t) => t.start_time as number));
  const t1 = Math.max(run.end_time ?? (isActive(run.status) ? now : 0), ...started.map((t) => t.end_time ?? now));
  const span = Math.max(1, t1 - t0);
  if (!started.length) return <div className="rounded-xl border border-[var(--divider)] bg-[var(--panel)]"><EmptyState compact art="chart" title="No task has started yet" description="Bars appear here as tasks begin." /></div>;
  return (
    <div className="rounded-xl border border-[var(--divider)] bg-[var(--panel)] p-3">
      <div className="mb-2 grid grid-cols-[180px_minmax(0,1fr)_72px] gap-3 px-2 text-[12px] text-[var(--muted)]"><span /><span className="flex justify-between"><span>0s</span><span>{fmtDuration(span)}</span></span><span /></div>
      <div className="space-y-1">
        {run.tasks.map((t) => {
          const left = t.start_time != null ? ((t.start_time - t0) / span) * 100 : 0;
          const width = t.start_time != null ? Math.max(0.8, (((t.end_time ?? now) - t.start_time) / span) * 100) : 0;
          const st = statusOf(t.status);
          const info = taskTypeInfo(t.type);
          return (
            <button key={t.task_key} type="button" onClick={() => onSelect(t.task_key)}
              className={cx("grid w-full cursor-pointer grid-cols-[180px_minmax(0,1fr)_72px] items-center gap-3 rounded-lg px-2 py-1.5 text-left transition-colors hover:bg-[var(--hover)]", t.task_key === selected && "bg-[var(--selected)] shadow-[inset_2px_0_0_var(--accent)]")}>
              <span className="flex min-w-0 items-center gap-2"><IconTile icon={info.icon} hue={info.hue} size="xs" /><span className="truncate font-medium">{t.task_key}</span></span>
              <span className="relative h-4 rounded-md bg-[var(--surface-1)]">
                {t.start_time != null && <span className={cx("absolute top-0 h-4 rounded-md", t.status === "running" && "animate-pulse")}
                  style={{ left: `${left}%`, width: `${Math.min(width, 100 - left)}%`, background: st.color, boxShadow: st.tone === "neutral" ? undefined : `0 0 12px -2px ${st.color}` }} />}
              </span>
              <span className="text-right tabular-nums text-[var(--muted)]">{t.start_time != null ? fmtDuration((t.end_time ?? now) - t.start_time) : "-"}</span>
            </button>
          );
        })}
      </div>
    </div>
  );
}

/** The distinct commits a run's Git folder tasks ran from, with the tasks that used each. */
function commitGroups(git: RunGit | null | undefined) {
  const groups = new Map<string, { repo_id: string; repo: string; branch: string; sha: string; tasks: string[] }>();
  for (const t of git?.tasks ?? []) {
    const key = `${t.repo_id}:${t.branch}:${t.sha}`;
    const g = groups.get(key);
    if (g) g.tasks.push(t.task_key); else groups.set(key, { repo_id: t.repo_id, repo: t.repo, branch: t.branch, sha: t.sha, tasks: [t.task_key] });
  }
  return [...groups.values()];
}

/** The for each node of the run graph: the task it repeats shows how many iterations succeeded, and failed or running when any is. */
function loopOf(t: TaskRun): CanvasTask["forEach"] {
  if (t.type !== "for_each") return undefined;
  const n = "task" in t.config ? t.config.task : null;
  if (!n) return { inner: null };
  const c = t.iterations;
  return { inner: { type: n.type, title: n.task_key, subtitle: c ? `${c.success} of ${c.total} succeeded` : "Waiting to start", status: c && c.failed > 0 ? "failed" : c && c.running > 0 ? "running" : t.status } };
}

export function RunDetail() {
  const { runId } = useParams<{ runId: string }>();
  const router = useRouter();
  const invalid = !/^[1-9]\d{0,15}$/.test(runId); // /jobs/1/runs/abc would otherwise show the server's path validation text
  const run = useAdaptiveFetch<Run>(invalid ? null : `/api/jobs/runs/${runId}`, (d) => (d && isActive(d.status) ? 1000 : 0));
  const meta = useFetch<Meta>("/api/jobs/meta");
  const r = run.data;
  const active = r ? isActive(r.status) : false;
  const now = useNow(1000, active);
  const [selected, setSelected] = useState<string | null>(null);
  const [view, setView] = useState<View>("graph");
  const [busy, setBusy] = useState<"cancel" | "repair" | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [repairDialog, setRepairDialog] = useState(false);

  const acting = useRef(false);

  async function act(kind: "cancel" | "repair", parameters?: Record<string, string>) {
    if (acting.current) return;
    acting.current = true;
    setBusy(kind);
    try {
      await api(`/api/jobs/runs/${runId}/${kind === "cancel" ? "cancel" : "retry"}`, { method: "POST", ...(parameters ? { body: JSON.stringify({ parameters }) } : {}) });
      toast.success(kind === "cancel" ? "Run canceled" : "Repair started");
      run.reload();
    } finally {
      acting.current = false;
      setBusy(null);
    }
  }

  if (!r) return invalid || run.error ? <div className="p-4"><EmptyState art="list" title="Could not open this run" description={invalid ? "This run does not exist. Run ids are whole numbers." : run.error} action={<Button href="/jobs/runs">Back to runs</Button>} /></div> : <DetailSkeleton />;

  const task = r.tasks.find((t) => t.task_key === selected) ?? defaultTask(r.tasks);
  const repairable = REPAIRABLE.includes(r.status);
  const failedCount = r.tasks.filter((t) => t.status === "failed" || t.status === "cancelled" || t.status === "skipped").length;
  const canvasTasks: CanvasTask[] = r.tasks.map((t) => ({
    key: t.task_key, type: t.type, title: t.task_key, depends_on: t.depends_on, outcomes: t.outcomes ?? {}, position: t.position, status: t.status, forEach: loopOf(t),
    subtitle: `${statusOf(t.status).label}${t.start_time != null ? ` · ${fmtDuration(runDuration(t, now))}` : ""}`,
  }));

  return (
    <div className="flex min-h-full flex-col p-4 pb-0">
      <PageHeader className="mb-0" icon={<RotateCcw />} iconHue={statusOf(r.status).tone === "ok" ? "emerald" : statusOf(r.status).tone === "err" ? "rose" : statusOf(r.status).tone === "info" ? "blue" : "violet"}
        breadcrumb={[{ label: "Jobs & Pipelines", href: "/jobs" }, { label: r.job_name, href: `/jobs/${r.job_id}?tab=runs` }, { label: `Run #${r.id}` }]}
        title={`Run #${r.id}`}
        description={
          <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <StatusBadge status={r.status} />
            <Badge>{triggerLabel(r.trigger)}</Badge>
            <span className="text-[12px]">{fmtDuration(runDuration(r, now))} · started {fmtTime(r.start_time ?? r.created_at)}</span>
          </span>
        }
        actions={
          <>
            {active && r.can_run && <Button icon={<Square />} onClick={() => void act("cancel").catch((e) => toast.error(e))} loading={busy === "cancel"}>Cancel run</Button>}
            {repairable && r.can_run && (
              <div className="flex gap-px">
                <Button variant="primary" className="rounded-r-none" icon={<RotateCcw />} loading={busy === "repair"} onClick={() => void act("repair").catch((e) => toast.error(e))}>Repair run</Button>
                <Menu align="end" trigger={<Button variant="primary" className="rounded-l-none px-2" aria-label="More repair options"><ChevronDown size={16} /></Button>}
                  items={[{ label: "Repair run with different settings", onSelect: () => setRepairDialog(true) }]} />
              </div>
            )}
            <Menu align="end" trigger={<IconButton label="More actions" icon={<EllipsisVertical />} />}
              items={[{ label: "Delete run", icon: <Trash2 />, danger: true, disabled: active || r.redacted, description: active ? "Cancel the run first" : r.redacted ? "Needs Can manage on this job" : undefined, onSelect: () => setConfirmDelete(true) }]} />
          </>
        }
        tabs={<Tabs<View> value={view} onChange={setView} tabs={[{ value: "graph", label: "Graph" }, { value: "list", label: "List", count: r.tasks.length }, { value: "timeline", label: "Timeline" }]} />} />
      {r.redacted && <RedactedNotice />}
      {repairable && r.can_run && <p className="mt-3 text-[var(--muted)]">Repair run re-runs the {failedCount} task{failedCount === 1 ? "" : "s"} that did not succeed and keeps the results of the others.</p>}

      <div className="mt-4 grid flex-1 grid-cols-[minmax(0,1fr)_380px] gap-4 pb-4 max-xl:grid-cols-1">
        <div className="min-w-0 space-y-5">
          {r.error && r.status !== "cancelled" && <ErrorBox>{r.error}</ErrorBox>}
          {view === "graph" && (
            <div className="h-[340px] overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--bg)]">
              <TaskCanvas readOnly tasks={canvasTasks} selected={task?.task_key ?? null} onSelect={(k) => k && setSelected(k)} />
            </div>
          )}
          {view === "list" && <TaskTable run={r} selected={task?.task_key} onSelect={setSelected} meta={meta.data} now={now} />}
          {view === "timeline" && <Timeline run={r} selected={task?.task_key} onSelect={setSelected} now={now} />}
          {task && <TaskOutput key={task.task_key} canViewLogs={r.can_run} jobId={r.job_id} runId={r.id} task={task} runActive={active} meta={meta.data} now={now} />}
        </div>
        <aside className="h-fit rounded-xl border border-[var(--divider)] bg-[var(--panel)] p-4" aria-label="Run details">
          <h2 className="mb-2 text-[12px] font-semibold uppercase tracking-[0.08em] text-[var(--muted)]">Run details</h2>
          <Row label="Job"><Link href={`/jobs/${r.job_id}`} className="text-[var(--link)] hover:underline">{r.job_name} <span className="text-[var(--muted)]">(ID {r.job_id})</span></Link></Row>
          <Row label="Run ID">{r.id}</Row>
          <Row label="Launched">{triggerLabel(r.trigger)}</Row>
          <Row label="Started">{fmtTime(r.start_time ?? r.created_at)}</Row>
          <Row label="Ended">{fmtTime(r.end_time)}</Row>
          <Row label="Duration">{fmtDuration(runDuration(r, now))}</Row>
          <Row label="Status"><StatusBadge status={r.status} /></Row>
          <Row label="Run as"><Identity name={r.run_as} kind={r.run_as_kind} /></Row>
          {r.started_by && r.started_by !== r.run_as && <Row label="Started by">{r.started_by}</Row>}
          {commitGroups(r.git).map((g, _i, all) => (
            <Row key={`${g.repo_id}:${g.branch}:${g.sha}`} label={all.length > 1 ? `Commit (${g.tasks.join(", ")})` : "Commit"}>
              <Link href={`/workspace/repos?repo=${g.repo_id}&tab=history`} className="mono text-[12px] text-[var(--link)] hover:underline" title={g.sha}>{g.sha.slice(0, 12)}</Link>
              <div className="text-[12px] text-[var(--muted)]">{g.repo} on {g.branch}{r.git?.push?.sha === g.sha && r.git.push.branch === g.branch ? `, pushed by ${r.git.push.pusher ?? "someone"}` : ""}</div>
            </Row>
          ))}
          <Row label="Parameters">
            {Object.keys(r.parameters ?? {}).length === 0 ? <span className="text-[var(--muted)]">No job parameters</span> : (
              <dl className="space-y-1">
                {Object.entries(r.parameters).map(([k, v]) => <div key={k} className="flex gap-2"><dt className="mono shrink-0 text-[12px]">{k}</dt><dd className="mono min-w-0 break-all text-[12px] text-[var(--muted)]">{v || "(empty)"}</dd></div>)}
              </dl>
            )}
          </Row>
        </aside>
      </div>

      {repairDialog && (
        <RunWithParametersDialog title="Repair run with different settings" confirmLabel="Repair run" values={r.parameters ?? {}} onClose={() => setRepairDialog(false)}
          description="Re-run the tasks that did not succeed with these parameter values. Tasks that already succeeded keep their results."
          onConfirm={async (values) => { await act("repair", values); setRepairDialog(false); }} />
      )}
      {confirmDelete && (
        <ConfirmDialog title="Delete run?" confirmLabel="Delete" message={<>This permanently deletes run #{r.id} and its logs.</>}
          onCancel={() => setConfirmDelete(false)}
          onConfirm={async () => { await api(`/api/jobs/runs/${r.id}`, { method: "DELETE" }); toast.success("Run deleted"); router.push(`/jobs/${r.job_id}?tab=runs`); }} />
      )}
    </div>
  );
}
