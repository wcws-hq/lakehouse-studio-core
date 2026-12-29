// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { ChevronDown, Code2, Copy, EllipsisVertical, Pencil, Play, Route, ShieldCheck, Trash2, Workflow } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, Dialog, EmptyState, IconButton, Menu, PageHeader, Tabs, toast } from "@/components/shell";
import { FeedbackLink } from "@/components/ml/FeedbackLink";
import { ConfirmDialog, FavoriteStar, RedactedNotice } from "./extra";
import { DetailSkeleton, StatusBadge, fmtAgo, useFetch } from "./ui";
import { JobEditor } from "./JobEditor";
import { JobRuns } from "./JobRuns";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { JobSidebar } from "./JobSidebar";
import { RunAsControl } from "./RunAs";
import { RunWithParametersDialog } from "./RunNowDialog";
import { cloneJobIn, draftFromJob, toPayload, withDefaults, type Draft } from "./draft";
import type { Job, Meta, Run } from "./types";

type Tab = "runs" | "tasks";

/** The job from the server plus a `save` that writes part of it back; every edit on the page goes through `save`. */
function useJob(id: number) {
  const [job, setJob] = useState<Job | null>(null);
  const [error, setError] = useState<string | null>(null);
  const saving = useRef(0);
  const invalid = !Number.isSafeInteger(id) || id < 1; // /jobs/abc would otherwise ask for /api/jobs/NaN and show the server's validation text

  useEffect(() => {
    if (invalid) return;
    let alive = true;
    const load = () => api<Job>(`/api/jobs/${id}`)
      .then((j) => { if (alive) { if (!saving.current) setJob(withDefaults(j)); setError(null); } })
      .catch((e: Error) => { if (alive) setError(e.message); });
    void load();
    const t = setInterval(load, 10000);
    return () => { alive = false; clearInterval(t); };
  }, [id, invalid]);

  const save = useCallback(async (patch: Partial<Draft>, optimistic = false) => {
    if (!job) return;
    saving.current++;
    if (optimistic && patch.tasks) setJob({ ...job, tasks: patch.tasks });
    try {
      const saved = await api<Job>(`/api/jobs/${job.id}`, { method: "PUT", body: JSON.stringify(toPayload({ ...draftFromJob(job), ...patch })) });
      setJob(withDefaults(saved));
    } catch (e) {
      saving.current--;
      if (optimistic) setJob(job);
      throw e;
    }
    saving.current--;
  }, [job]);

  return { job, setJob, error: invalid ? "This job does not exist. Job ids are whole numbers." : error, save };
}

export function JobDetail() {
  const id = Number(useParams<{ id: string }>().id);
  const router = useRouter();
  const search = useSearchParams();
  const { job, setJob, error: loadError, save } = useJob(id);
  const meta = useFetch<Meta>("/api/jobs/meta");
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [dialog, setDialog] = useState<"settings" | "json" | "access" | null>(null);
  const [launching, setLaunching] = useState(false);
  const launchLock = useRef(false);
  const [renaming, setRenaming] = useState<string | null>(null);

  async function launch(parameters?: Record<string, string>) {
    const run = await api<Run>(`/api/jobs/${id}/run`, { method: "POST", body: JSON.stringify({ parameters: parameters ?? {} }) });
    toast.success("Run started", { action: { label: "View run", href: `/jobs/${id}/runs/${run.id}` } });
    router.push(`/jobs/${id}/runs/${run.id}`);
  }
  async function runNow() {
    if (launchLock.current) return; // a double click arrives before the button shows its loading state
    launchLock.current = true;
    setLaunching(true);
    try { await launch(); } catch (e) { toast.error(e); setLaunching(false); launchLock.current = false; }
  }
  async function cloneJob() {
    if (!job) return;
    try {
      const copy = await api<Job>("/api/jobs", { method: "POST", body: JSON.stringify(cloneJobIn(job)) });
      toast.success("Job cloned", { action: { label: "Open", href: `/jobs/${copy.id}` } });
      router.push(`/jobs/${copy.id}`);
    } catch (e) { toast.error(e); }
  }
  async function rename(name: string) {
    setRenaming(null);
    if (!job || !name.trim() || name.trim() === job.name) return;
    try { await save({ name: name.trim() }); toast.success("Job renamed"); } catch (e) { toast.error(e); }
  }

  if (!job || !meta.data) {
    const failure = loadError ?? meta.error;
    return failure
      ? <div className="p-4"><EmptyState art="list" title="Could not open this job" description={failure} action={<Button href="/jobs">Back to Jobs &amp; Pipelines</Button>} /></div>
      : <DetailSkeleton />;
  }
  const tab: Tab = search.get("tab") === "runs" ? "runs" : search.get("tab") === "tasks" ? "tasks" : job.recent_runs.length > 0 ? "runs" : "tasks";
  const noTasks = job.tasks.length === 0;
  const pipeline = job.kind === "pipeline";
  const latest = job.recent_runs[0];
  const trigger = job.schedule ?? job.continuous ?? job.file_arrival;
  const triggerBadge = job.schedule ? { text: "Scheduled", tone: "info" as const } : job.continuous ? { text: "Continuous", tone: "violet" as const } : job.file_arrival ? { text: "File arrival", tone: "cyan" as const } : { text: "Manual", tone: "neutral" as const };

  return (
    <div className="flex min-h-full flex-col p-4 pb-0">
      <PageHeader className="mb-0" icon={pipeline ? <Route /> : <Workflow />} iconHue={pipeline ? "violet" : "blue"}
        breadcrumb={[{ label: "Jobs & Pipelines", href: "/jobs" }, { label: job.name }]}
        title={renaming !== null ? (
          <input autoFocus aria-label="Job name" value={renaming} maxLength={200} onChange={(e) => setRenaming(e.target.value)} onBlur={() => void rename(renaming)}
            onKeyDown={(e) => { if (e.key === "Enter") void rename(renaming); if (e.key === "Escape") setRenaming(null); }}
            className="h-8 w-full max-w-[640px] rounded border border-[var(--accent)] bg-[var(--surface-2)] px-2 text-[22px] font-semibold leading-7 tracking-[-0.02em] shadow-[0_0_0_3px_var(--ring)] outline-none" />
        ) : (
          <span className="group inline-flex max-w-full items-center gap-2 align-top">
            <span className="truncate" title={job.name}>{job.name}</span>
            {job.can_manage && <button type="button" aria-label="Rename job" onClick={() => setRenaming(job.name)}
              className="cursor-pointer rounded text-[var(--muted)] opacity-0 hover:text-[var(--text)] focus-visible:opacity-100 group-hover:opacity-100"><Pencil size={15} /></button>}
            <FavoriteStar jobId={job.id} favorite={job.favorite} onChange={(favorite) => setJob({ ...job, favorite })} />
          </span>
        )}
        description={
          <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <Badge tone={pipeline ? "violet" : "info"}>{pipeline ? "ETL pipeline" : "Job"}</Badge>
            <Badge tone={trigger && "paused" in trigger && trigger.paused ? "warn" : triggerBadge.tone} dot>{trigger && "paused" in trigger && trigger.paused ? "Paused" : triggerBadge.text}</Badge>
            {latest && <><StatusBadge status={latest.status} /><span className="text-[12px]">last run {fmtAgo(latest.start_time ?? latest.created_at)}</span></>}
            <span className="inline-flex min-w-0 items-center gap-1 text-[12px]">
              <span className="text-[var(--muted)]">Run as</span>
              <RunAsControl job={job} options={meta.data.run_as_options} onChange={(j) => setJob(withDefaults(j))} />
            </span>
          </span>
        }
        actions={
          <>
            <span className="mr-1 max-lg:hidden"><FeedbackLink area="Jobs" /></span>
            <Menu align="end" trigger={<IconButton label="More actions" icon={<EllipsisVertical />} />} items={[
              { label: "Clone job", icon: <Copy />, onSelect: cloneJob, disabled: !job.can_manage, description: job.can_manage ? undefined : "Needs Can manage on this job: cloning copies its task settings" },
              { label: "Manage access", icon: <ShieldCheck />, onSelect: () => setDialog("access") },
              { label: "View as JSON", icon: <Code2 />, onSelect: () => setDialog("json") },
              { type: "separator" },
              { label: "Delete job", icon: <Trash2 />, danger: true, disabled: !job.can_manage, description: job.can_manage ? undefined : "Needs Can manage on this job", onSelect: () => setConfirmDelete(true) },
            ]} />
            <div className="flex gap-px">
              <Button variant="primary" className="rounded-r-none" icon={<Play />} onClick={runNow} loading={launching} disabled={noTasks || !job.can_run} title={!job.can_run ? "Running a job needs Can manage run on it" : noTasks ? "Add a task before running this job" : undefined}>Run now</Button>
              <Menu align="end" disabled={noTasks || !job.can_run} trigger={<Button variant="primary" className="rounded-l-none px-2" aria-label="Additional run options" disabled={noTasks || !job.can_run}><ChevronDown size={16} /></Button>}
                items={[{ label: "Run now with different settings", onSelect: () => setDialog("settings") }]} />
            </div>
          </>
        }
        tabs={<Tabs<Tab> value={tab} onChange={(t) => router.replace(`/jobs/${id}?tab=${t}`, { scroll: false })}
          tabs={[{ value: "runs", label: "Runs" }, { value: "tasks", label: "Tasks" }]} />} />
      {!job.can_manage && <RedactedNotice />}

      {tab === "runs" ? (
        <div className="min-h-0 flex-1 pb-4 pt-4"><JobRuns jobId={id} /></div>
      ) : (
        <div className="grid min-h-0 flex-1 grid-cols-[minmax(0,1fr)_455px] gap-4 pb-4 pt-4 max-xl:grid-cols-1">
          <div className="h-[calc(100vh-250px)] min-h-[560px]"><JobEditor key={job.id} job={job} meta={meta.data} onSave={save} /></div>
          <div className="h-[calc(100vh-250px)] min-h-[560px] rounded-xl border border-[var(--divider)] bg-[var(--panel)] max-xl:h-auto"><JobSidebar job={job} meta={meta.data} onSave={save} onJobChange={(j) => setJob(withDefaults(j))} /></div>
        </div>
      )}

      {dialog === "access" && <ObjectAccessDialog open kind="job" objectId={String(job.id)} title={job.name} canEdit={job.can_manage} onClose={() => setDialog(null)} />}
      {dialog === "settings" && (
        <RunWithParametersDialog title="Run now with different settings" confirmLabel="Run now"
          description="Override job parameters for this run. Tasks read them as {{job.parameters.name}}. The values are stored on the run."
          values={Object.fromEntries(job.parameters.map((p) => [p.name, p.default]))} onClose={() => setDialog(null)}
          onConfirm={(values) => launch(values)} />
      )}
      {dialog === "json" && (
        <Dialog title="Job as JSON" width={720} onClose={() => setDialog(null)} footer={<Button onClick={() => setDialog(null)}>Close</Button>}>
          <pre className="mono max-h-[50vh] overflow-auto rounded-lg border border-[var(--divider)] bg-[var(--bg)] p-3 text-[12px] leading-5">{JSON.stringify(toPayload(draftFromJob(job)), null, 2)}</pre>
        </Dialog>
      )}
      {confirmDelete && (
        <ConfirmDialog title={`Delete ${job.kind === "pipeline" ? "pipeline" : "job"}?`} confirmLabel="Delete"
          message={<>This permanently deletes <b className="text-[var(--text)]">{job.name}</b> and its run history.</>}
          onCancel={() => setConfirmDelete(false)}
          onConfirm={async () => { await api(`/api/jobs/${id}`, { method: "DELETE" }); toast.success(`${job.kind === "pipeline" ? "Pipeline" : "Job"} deleted`); router.push("/jobs"); }} />
      )}
    </div>
  );
}
