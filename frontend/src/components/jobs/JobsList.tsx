// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ChevronDown, Copy, DatabaseZap, FileSearch, MoreVertical, Play, Plus, Route, ShieldCheck, Star, Trash2, User, Workflow } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, EmptyState, IconButton, IconTile, Menu, SearchInput, toast, type BadgeTone } from "@/components/shell";
import type { PipelineSummary } from "@/components/ingestion/types";
import { useCanChange } from "@/components/auth/session";
import { Segmented, cx, fmtAgo, statusOf, useFetch } from "./ui";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { ConfirmDialog, FavoriteStar, FilterMenu } from "./extra";
import { CREATE_OPTIONS, JobsHeader } from "./JobsHeader";
import { DataGrid, useStoredState, type GridColumn, type GridSort } from "./table";
import { computeName } from "./computeTarget";
import { JobRunAs } from "./RunAs";
import { cloneJobIn } from "./draft";
import type { Job, Meta, Run } from "./types";
import { useCreateJob } from "./useCreateJob";

type KindFilter = "all" | "job" | "pipeline";
type Scope = "owned" | "accessible" | "favorites";
type RowKind = "job" | "etl" | "ingestion";

type RecentRun = { id: number; status: string; when: number; href: string };

/** One line of the list: a job, an ETL pipeline or an ingestion pipeline. */
type Row = {
  key: string;
  kind: RowKind;
  id: number;
  name: string;
  href: string;
  owner: string | null;
  createdBy: string | null;
  runAs: string | null;
  tags: Record<string, string>;
  trigger: { label: string; details: string; tone: BadgeTone | "violet" | "cyan" };
  tasks: number;
  compute: string;
  recent: RecentRun[];
  /** Only jobs can be favorites; null for ingestion pipelines. */
  favorite: boolean | null;
  job: Job | null;
  /** Ingestion pipelines carry their own levels; null for jobs. */
  pipeline: { can_run: boolean; can_manage: boolean } | null;
};

const TYPE_LABEL: Record<RowKind, string> = { job: "Job", etl: "ETL pipeline", ingestion: "Ingestion pipeline" };
const TYPE_ICON = { job: Workflow, etl: Route, ingestion: DatabaseZap };
const TYPE_TONE = { job: "info", etl: "violet", ingestion: "cyan" } as const;

const tagText = (k: string, v: string) => (v ? `${k}:${v}` : k);

/** Trigger kind and details; the first trigger configured wins, a paused one reads "Paused". */
function jobTrigger(job: Job): Row["trigger"] {
  if (job.schedule) return { label: job.schedule.paused ? "Paused" : "Scheduled", tone: job.schedule.paused ? "warn" : "info", details: `${job.schedule.cron} (${job.schedule.timezone})` };
  if (job.continuous) return { label: job.continuous.paused ? "Paused" : "Continuous", tone: job.continuous.paused ? "warn" : "violet", details: "Always running" };
  if (job.file_arrival) return { label: job.file_arrival.paused ? "Paused" : "File arrival", tone: job.file_arrival.paused ? "warn" : "cyan", details: job.file_arrival.path };
  return { label: "Manual", tone: "neutral", details: "-" };
}

function pipelineTrigger(p: PipelineSummary): Row["trigger"] {
  const s = p.schedule;
  if (!s) return { label: "Manual", tone: "neutral", details: "-" };
  return { label: s.enabled ? "Scheduled" : "Paused", tone: s.enabled ? "info" : "warn", details: s.type === "cron" ? `${s.cron} (${s.timezone})` : `Every ${s.seconds} seconds` };
}

function jobRow(j: Job, meta: Meta | null): Row {
  return {
    key: `job-${j.id}`, kind: j.kind === "pipeline" ? "etl" : "job", id: j.id, name: j.name, href: `/jobs/${j.id}`, owner: j.owner, tags: j.tags,
    createdBy: j.created_by, runAs: j.run_as ?? j.owner, // Match the jobs API's unattended-run identity.
    trigger: jobTrigger(j), tasks: j.tasks.length, favorite: j.favorite, job: j, pipeline: null,
    compute: [...new Set(j.tasks.map((t) => computeName(t.config.run_on, meta)))].join(", "),
    recent: [...j.recent_runs].reverse().map((r) => ({ id: r.id, status: r.status, when: r.start_time ?? r.created_at, href: `/jobs/${j.id}/runs/${r.id}` })),
  };
}

function pipelineRow(p: PipelineSummary): Row {
  return {
    key: `ingestion-${p.id}`, kind: "ingestion", id: p.id, name: p.name, href: `/ingestion/pipelines/${p.id}`, tags: {},
    owner: p.created_by, createdBy: p.created_by, runAs: p.run_as,
    trigger: pipelineTrigger(p), tasks: 1, favorite: null, job: null, pipeline: { can_run: p.can_run, can_manage: p.can_manage }, compute: p.engine,
    recent: p.last_run ? [{ id: p.last_run.id, status: p.last_run.status, when: p.last_run.started_at, href: `/ingestion/pipelines/${p.id}` }] : [],
  };
}

function TypeCell({ row }: { row: Row }) {
  const Icon = TYPE_ICON[row.kind];
  return <Badge tone={TYPE_TONE[row.kind]} icon={<Icon />}>{TYPE_LABEL[row.kind]}</Badge>;
}

function RecentRuns({ row }: { row: Row }) {
  if (row.recent.length === 0) return <span className="text-[var(--muted)]">-</span>;
  return (
    <div className="flex items-center gap-1">
      {row.recent.map((r) => {
        const st = statusOf(r.status);
        return (
          <Link key={r.id} href={r.href} title={`Run ${r.id}: ${st.label}, ${fmtAgo(r.when)}`} aria-label={`Run ${r.id}: ${st.label}`}
            className={cx("h-4 w-1.5 rounded-full transition-transform hover:scale-y-125", r.status === "running" && "animate-pulse")}
            style={{ background: st.color, opacity: r.status === "pending" ? 0.5 : 1, boxShadow: st.tone === "neutral" ? undefined : `0 0 8px -2px ${st.color}` }} />
        );
      })}
    </div>
  );
}

const CREATE_CARD = "group flex items-center gap-3 rounded-xl border border-[var(--line)] bg-[var(--panel)] p-3.5 shadow-[var(--shadow-card)] transition-[border-color,background-color,transform] hover:-translate-y-px hover:border-[var(--line-strong)] hover:bg-[var(--surface-3)]";

export function JobsList() {
  const router = useRouter();
  const create = useCreateJob();
  const [createOpen, setCreateOpen] = useStoredState("ls.jobs.createOpen", true);
  const [text, setText] = useState("");
  const [q, setQ] = useState("");
  const [kind, setKind] = useState<KindFilter>("all");
  const [scope, setScope] = useState<Scope>("accessible");
  const [tags, setTags] = useState<string[]>([]);
  const [runAs, setRunAs] = useState<string[]>([]);
  const [sort, setSort] = useState<GridSort>({ id: "name", dir: "asc" });
  const [toDelete, setToDelete] = useState<Row | null>(null);
  const [sharing, setSharing] = useState<Row | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const canChange = useCanChange();

  useEffect(() => {
    const t = setTimeout(() => setQ(text.trim()), 250);
    return () => clearTimeout(t);
  }, [text]);

  // "/" jumps to the filter box, like the workspace search shortcut.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "/" || e.metaKey || e.ctrlKey || e.altKey) return;
      const t = e.target as HTMLElement;
      if (t.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName)) return;
      e.preventDefault();
      document.getElementById("jobs-filter")?.focus();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const params = new URLSearchParams();
  if (q) params.set("q", q);
  if (scope === "owned") params.set("owned_by_me", "true");
  if (scope === "favorites") params.set("favorites", "true");

  const meta = useFetch<Meta>("/api/jobs/meta");
  const jobs = useFetch<Job[]>(`/api/jobs?${params}`, 5000);
  const pipelines = useFetch<{ items: PipelineSummary[] }>("/api/ingestion/pipelines", 5000);

  const runAsOptions = useMemo(() => {
    const names = new Set(meta.data?.run_as);
    for (const p of pipelines.data?.items ?? []) if (p.run_as) names.add(p.run_as);
    for (const j of jobs.data ?? []) names.add(j.run_as ?? j.owner);
    return [...names].sort();
  }, [meta.data, pipelines.data, jobs.data]);

  const rows = useMemo(() => {
    if (!jobs.data || !pipelines.data) return null;
    const needle = q.toLowerCase();
    const ingestion = scope === "favorites"
      ? []
      : pipelines.data.items.filter((p) => !needle || p.name.toLowerCase().includes(needle) || String(p.id) === needle).map(pipelineRow);
    const all = [...jobs.data.map((j) => jobRow(j, meta.data)), ...ingestion]
      .filter((r) => (kind === "all" || (kind === "job" ? r.kind === "job" : r.kind !== "job")) &&
        (tags.length === 0 || Object.entries(r.tags).some(([k, v]) => tags.includes(tagText(k, v)))) &&
        (scope !== "owned" || (r.owner != null && r.owner === meta.data?.user)) &&
        (runAs.length === 0 || (r.runAs != null && runAs.includes(r.runAs))));
    all.sort((a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: "base" }) * (sort.dir === "asc" ? 1 : -1));
    return all;
  }, [jobs.data, pipelines.data, q, scope, kind, tags, runAs, sort.dir, meta.data]);

  const columns = useMemo<GridColumn<Row>[]>(() => [
    { id: "name", label: "Name", width: 252, minWidth: 140, required: true, sortable: true,
      cell: (r) => <Link href={r.href} title={r.name} className="font-medium text-[var(--link)] hover:underline">{r.name}</Link> },
    { id: "type", label: "Type", width: 260, minWidth: 150, cell: (r) => <TypeCell row={r} /> },
    { id: "tags", label: "Tags", width: 254,
      cell: (r) => <div className="flex flex-wrap gap-1 whitespace-normal">{Object.entries(r.tags).map(([k, v]) => <Badge key={k} className="max-w-[180px] truncate">{v ? `${k}: ${v}` : k}</Badge>)}</div> },
    { id: "id", label: "ID", width: 100, defaultVisible: false, cell: (r) => r.id },
    { id: "run_as", label: "Run as", width: 200, cell: (r) => (r.job ? <JobRunAs job={r.job} /> : r.runAs ?? "-") },
    { id: "created_by", label: "Created by", width: 158, defaultVisible: false, cell: (r) => r.createdBy ?? "-" },
    { id: "tasks", label: "Tasks", width: 90, defaultVisible: false, cell: (r) => r.tasks },
    { id: "compute", label: "Compute", width: 160, defaultVisible: false, cell: (r) => r.compute },
    { id: "trigger", label: "Trigger", width: 132, minWidth: 116, cell: (r) => <Badge tone={r.trigger.tone} dot>{r.trigger.label}</Badge> },
    { id: "trigger_details", label: "Trigger details", width: 200, defaultVisible: false,
      cell: (r) => <span className="mono text-[12px]" title={r.trigger.details}>{r.trigger.details}</span> },
    { id: "recent", label: "Recent runs", width: 145, minWidth: 96, cell: (r) => <RecentRuns row={r} /> },
  ], []);

  const reload = () => { jobs.reload(); pipelines.reload(); };

  async function runNow(row: Row) {
    setBusy(row.key);
    try {
      const run = await api<Run>(row.kind === "ingestion" ? `/api/ingestion/pipelines/${row.id}/run` : `/api/jobs/${row.id}/run`, { method: "POST" });
      toast.success("Run started", { description: row.name, action: { label: "View run", href: row.kind === "ingestion" ? row.href : `/jobs/${row.id}/runs/${run.id}` } });
      reload();
    } catch (e) { toast.error(e); }
    finally { setBusy(null); }
  }

  async function clone(row: Row, job: Job) {
    setBusy(row.key);
    const body = cloneJobIn(job);
    try {
      const created = await api<Job>("/api/jobs", { method: "POST", body: JSON.stringify(body) });
      toast.success("Job cloned", { description: created.name });
      router.push(`/jobs/${created.id}`);
    } catch (e) { toast.error(e); setBusy(null); }
  }

  async function toggleFavorite(job: Job) {
    try { await api(`/api/jobs/${job.id}/favorite`, { method: "POST", body: JSON.stringify({ favorite: !job.favorite }) }); toast.success(job.favorite ? "Removed from favorites" : "Added to favorites", { description: job.name }); jobs.reload(); }
    catch (e) { toast.error(e); }
  }

  const userLabel = (u: string) => (u === meta.data?.user ? `Me (${u})` : u);

  const filtering = q !== "" || kind !== "all" || scope !== "accessible" || tags.length > 0 || runAs.length > 0;
  const clearFilters = () => { setText(""); setQ(""); setKind("all"); setScope("accessible"); setTags([]); setRunAs([]); };

  return (
    <div className="p-4">
      <JobsHeader active="jobs" />

      {canChange && (
        <button type="button" onClick={() => setCreateOpen(!createOpen)} aria-expanded={createOpen} className="mb-2 flex h-6 cursor-pointer items-center gap-1.5 rounded text-[var(--muted)] hover:text-[var(--text)]">
          <ChevronDown size={14} aria-hidden className={cx("transition-transform", !createOpen && "-rotate-90")} />
          <h2 className="text-[12px] font-semibold uppercase tracking-[0.08em]">Create new</h2>
        </button>
      )}
      {createOpen && canChange && (
        <div className="mb-5 grid grid-cols-1 gap-3 md:grid-cols-3">
          {CREATE_OPTIONS.map((c) => {
            const { kind: createKind, href } = c;
            const body = (
              <>
                <IconTile icon={<c.icon />} hue={c.hue} size="lg" />
                <span className="min-w-0">
                  <span className="block font-semibold leading-5">{c.title}</span>
                  <span className="block leading-4 text-[var(--muted)]">{c.text}</span>
                </span>
              </>
            );
            return createKind
              ? <button key={createKind} type="button" onClick={() => { void create(createKind); }} className={cx(CREATE_CARD, "cursor-pointer text-left")}>{body}</button>
              : <Link key={href} href={href} className={CREATE_CARD}>{body}</Link>;
          })}
        </div>
      )}

      <div className="mb-4 flex min-w-0 flex-wrap items-center gap-2">
        <SearchInput id="jobs-filter" aria-label="Filter by name or ID" placeholder="Filter by name or ID" value={text} onValueChange={setText} wrapperClassName="w-[220px]!" />
        <Segmented label="Type" value={kind} onChange={setKind} options={[{ value: "all", label: "All" }, { value: "job", label: "Jobs" }, { value: "pipeline", label: "Pipelines" }]} />
        <Segmented label="Scope" value={scope} onChange={setScope}
          options={[{ value: "owned", label: "Owned by me" }, { value: "accessible", label: "Accessible by me" }, { value: "favorites", label: "Favorites" }]} />
        <FilterMenu title="Tags" searchLabel="Search tag keys" options={(meta.data?.tags ?? []).map((t) => ({ value: t, label: t }))} value={tags} onChange={setTags} />
        <FilterMenu title="Run as" options={runAsOptions.map((u) => ({ value: u, label: userLabel(u), icon: <User /> }))} value={runAs} onChange={setRunAs} />
      </div>

      <DataGrid<Row> storageKey="jobs" columns={columns} rows={rows} rowKey={(r) => r.key}
        sort={sort} onSort={(id) => setSort((s) => ({ id, dir: s.dir === "asc" ? "desc" : "asc" }))}
        error={jobs.error ?? pipelines.error} onRetry={reload}
        leading={{ cell: (r) => (r.job ? <FavoriteStar jobId={r.job.id} favorite={r.job.favorite} onChange={jobs.reload} disabled={!canChange} /> : null) }}
        actions={(r) => {
          const job = r.job;
          return (
            <Menu align="end" trigger={<IconButton label={`Actions for ${r.name}`} icon={<MoreVertical />} size="sm" tooltip={false} />}
              items={[
                { label: "Run now", icon: <Play />, onSelect: () => runNow(r), disabled: busy === r.key || !canChange || (job ? !job.can_run : false) || (r.pipeline ? !r.pipeline.can_run : false),
                  description: !canChange ? "Your role is read-only" : job && !job.can_run ? "Needs Can manage run on this job" : r.pipeline && !r.pipeline.can_run ? "Needs CAN_RUN on this pipeline" : undefined },
                ...(job ? [
                  { label: "Clone", icon: <Copy />, onSelect: () => clone(r, job), disabled: busy === r.key || !canChange || !job.can_manage,
                    description: !canChange ? "Your role is read-only" : !job.can_manage ? "Needs Can manage on this job: cloning copies its task settings" : undefined },
                  { label: "Manage access", icon: <ShieldCheck />, onSelect: () => setSharing(r) },
                  { label: job.favorite ? "Remove from favorites" : "Add to favorites", icon: <Star />, onSelect: () => toggleFavorite(job), disabled: !canChange },
                ] : []),
                { type: "separator" as const },
                { label: "Delete", icon: <Trash2 />, danger: true, onSelect: () => setToDelete(r), disabled: !canChange || (job ? !job.can_manage : false) || (r.pipeline ? !r.pipeline.can_manage : false),
                  description: !canChange ? "Your role is read-only" : job && !job.can_manage ? "Needs Can manage on this job" : r.pipeline && !r.pipeline.can_manage ? "Needs CAN_MANAGE on this pipeline" : undefined },
              ]} />
          );
        }}
        empty={filtering
          ? <EmptyState art="search" title="Nothing matches these filters" description="Try a different name or ID, or clear the filters to see every job and pipeline." action={<Button icon={<FileSearch />} onClick={clearFilters}>Clear filters</Button>} />
          : <EmptyState art="list" title="No jobs or pipelines yet" description="Create a job to run dbt commands, SQL, Python or notebooks on a schedule, or an ETL pipeline for your dbt models."
              action={canChange ? <Button variant="primary" icon={<Plus />} onClick={() => { void create("job"); }}>Create job</Button> : undefined} />} />

      {sharing?.job && <ObjectAccessDialog open kind="job" objectId={String(sharing.job.id)} title={sharing.name} canEdit={sharing.job.can_manage} onClose={() => setSharing(null)} />}
      {toDelete && (
        <ConfirmDialog title={`Delete ${toDelete.kind === "job" ? "job" : "pipeline"}?`} confirmLabel="Delete"
          message={<>This permanently deletes <b className="text-[var(--text)]">{toDelete.name}</b> and its run history.</>}
          onCancel={() => setToDelete(null)}
          onConfirm={async () => {
            await api(toDelete.kind === "ingestion" ? `/api/ingestion/pipelines/${toDelete.id}` : `/api/jobs/${toDelete.id}`, { method: "DELETE" });
            toast.success(`${toDelete.kind === "job" ? "Job" : "Pipeline"} deleted`, { description: toDelete.name });
            setToDelete(null);
            reload();
          }} />
      )}
    </div>
  );
}
