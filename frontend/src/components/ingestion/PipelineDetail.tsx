// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Fragment, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { Ban, ChevronDown, ChevronRight, Ellipsis, Pause, Pencil, Play, RotateCcw, ShieldCheck, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { READ_ONLY_REASON, useHasPermission } from "@/components/auth/session";
import { Badge, Button, EmptyState, Field, IconButton, Input, Menu, Page, PageHeader, Skeleton, Tabs, toast } from "@/components/shell";
import { formatDate, timeAgo } from "@/components/workspace/ui";
import { ConfirmDialog } from "@/components/jobs/extra";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { StatusBadge, fmtDuration, useFetch } from "@/components/jobs/ui";
import { KIND_HUE, KIND_ICON } from "./kinds";
import { DEFAULT_RETRY, retryErrors, retrySummary, type RetryPolicy } from "@/components/retry/RetryPolicyEditor";
import { Notice, RetrySection, SchedulePicker, Section, TargetPicker, nameProblem, targetNote, useTargetCheck } from "./parts";
import PipelineForm from "./PipelineForm";
import PipelineTables from "./PipelineTables";
import { KIND_LABEL, describeSchedule, type Attempt, type PipelineDetail, type Run, type Schedule, type Target } from "./types";


const NEEDS_RUN = "Needs CAN_RUN on this pipeline";
const NEEDS_MANAGE = "Needs CAN_MANAGE on this pipeline";
function sourceSummary(p: PipelineDetail): string {
  const s = p.source as Record<string, string | undefined>;
  switch (p.kind) {
    case "upload": return `${s.filename} (${(s.format ?? "").toUpperCase()})`;
    case "database": return `${s.dialect}: ${s.dialect === "sqlite" ? s.database : `${s.host}/${s.database}`}`;
    case "rest": return `${s.method} ${s.base_url}${s.path ?? ""}`;
    default: return `${s.location} (${s.glob})`;
  }
}

function changeText(c: Run["schema_changes"][number]): string {
  if (c.kind === "table_created") return `${c.table}: table created with ${c.columns} columns`;
  if (c.kind === "column_added") return `${c.table}: column ${c.column} added (${c.type})`;
  return `${c.table}: column ${c.column} dropped`;
}

/** The attempt a run is waiting to retry after, while it sits in backoff. */
function waitingAttempt(run: Run): Attempt | null {
  const last = run.attempts[run.attempts.length - 1];
  return run.status === "running" && last?.status === "failed" && last.retry_at !== null && last.retry_at > Date.now() ? last : null;
}

/** Seconds left until `at`, redrawn every second. The data itself arrives through the page poll. */
function Countdown({ at }: { at: number }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);
  return <>{fmtDuration(Math.max(0, Math.ceil((at - now) / 1000) * 1000))}</>;
}

function AttemptList({ attempts }: { attempts: Attempt[] }) {
  return (
    <div>
      <div className="mb-1 font-semibold">Attempts</div>
      <ul className="divide-y divide-[var(--divider)] rounded-lg border border-[var(--line)] bg-[var(--bg)]">
        {attempts.map((a) => (
          <li key={a.attempt} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2">
            <span className="w-16 font-medium">Attempt {a.attempt}</span>
            <StatusBadge status={a.status} />
            <span className="text-[var(--muted)]" title={formatDate(a.started_at)}>
              {formatDate(a.started_at)}{a.ended_at !== null ? `, ${fmtDuration(a.ended_at - a.started_at)}` : ""}
            </span>
            {a.delay_ms > 0 && <span className="text-[var(--muted)]">waited {fmtDuration(a.delay_ms)} before</span>}
            {a.error && <span className="min-w-0 max-w-full whitespace-pre-wrap break-words text-[var(--err)]">{a.error}</span>}
            {a.retry_at !== null && <span className="text-[var(--muted)]">retry scheduled for {formatDate(a.retry_at)}</span>}
            {a.retry_note && <span className="text-[var(--muted)]">{a.retry_note}</span>}
          </li>
        ))}
      </ul>
    </div>
  );
}

function RunRow({ run, canReadOutput }: { run: Run; canReadOutput: boolean }) {
  const [open, setOpen] = useState(false);
  const td = "px-3 py-1.5";
  return (
    <Fragment>
      <tr onClick={() => setOpen((o) => !o)} className="h-[var(--row-h)] cursor-pointer border-b border-[var(--divider)] hover:bg-[var(--hover)]">
        <td className={td}>
          <button type="button" aria-expanded={open} aria-label={open ? "Hide run details" : "Show run details"} onClick={(e) => { e.stopPropagation(); setOpen((o) => !o); }} className="flex cursor-pointer text-[var(--muted)] hover:text-[var(--text)]">
            {open ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
          </button>
        </td>
        <td className={td}><StatusBadge status={run.status} /></td>
        <td className={`${td} capitalize`}>{run.trigger}</td>
        <td className={td} title={formatDate(run.started_at)}>{timeAgo(run.started_at)}</td>
        <td className={td}>{fmtDuration(run.duration_ms)}</td>
        <td className={`${td} tabular-nums`}>{run.rows_loaded.toLocaleString()}</td>
        <td className={`${td} hidden max-w-[200px] truncate xl:table-cell`} title={run.tables.map((t) => t.name).join(", ")}>{run.tables.map((t) => t.name).join(", ") || "-"}</td>
        <td className={td}>{run.schema_changes.length > 0 ? <Badge tone="warn">{run.schema_changes.length} change{run.schema_changes.length === 1 ? "" : "s"}</Badge> : <span className="text-[var(--muted)]">None</span>}</td>
        <td className={`${td} hidden max-w-[280px] truncate text-[var(--err)] xl:table-cell`} title={run.error ?? undefined}>{run.error ?? ""}</td>
      </tr>
      {open && (
        <tr className="border-b border-[var(--divider)] bg-[var(--surface-1)]">
          <td colSpan={9} className="space-y-3 px-6 py-3 text-[13px]">
            {!canReadOutput && <Notice>The log and error text of a run are shown to people who can change pipelines (the catalog.write permission). Ask an admin for the Editor role.</Notice>}
            {run.error && <Notice tone="err"><span className="whitespace-pre-wrap break-words">{run.error}</span></Notice>}
            {run.attempts.length > 0 && <AttemptList attempts={run.attempts} />}
            {run.tables.length > 0 && (
              <div>
                <div className="mb-1 font-semibold">Tables</div>
                {run.tables.map((t) => (
                  <div key={t.name} className="flex flex-wrap gap-3">
                    <span className="mono">{t.schema}.{t.name}</span><span className="text-[var(--muted)]">{t.action}, {t.rows.toLocaleString()} rows</span>
                    {t.catalog && <Link href={`/catalog?obj=${t.catalog}/${t.schema}/${t.name}`} className="text-[var(--link)] hover:underline">Open in Catalog</Link>}
                  </div>
                ))}
              </div>
            )}
            {run.schema_changes.length > 0 && <div><div className="mb-1 font-semibold">Schema changes</div>{run.schema_changes.map((c, i) => <div key={i}>{changeText(c)}</div>)}</div>}
            {run.files.length > 0 && <div><div className="mb-1 font-semibold">Files read ({run.files.length})</div><div className="mono max-h-32 overflow-auto">{run.files.map((f) => <div key={f}>{f}</div>)}</div></div>}
            {run.log && <div><div className="mb-1 font-semibold">Log</div><pre className="mono max-h-56 overflow-auto whitespace-pre-wrap rounded-lg border border-[var(--line)] bg-[var(--bg)] p-3 text-[12px] text-[var(--muted)]">{run.log}</pre></div>}
          </td>
        </tr>
      )}
    </Fragment>
  );
}

function DetailSkeleton() {
  return (
    <Page>
      <div role="status" aria-label="Loading pipeline" className="space-y-4">
        <Skeleton className="h-4 w-48" />
        <div className="flex items-center gap-3"><Skeleton className="size-10 rounded-[10px]" /><div className="space-y-2"><Skeleton className="h-5 w-64" /><Skeleton className="h-3 w-40" /></div></div>
        <Skeleton className="mt-6 h-8 w-64" />
        {Array.from({ length: 4 }, (_, i) => <Skeleton key={i} className="h-9 w-full" />)}
      </div>
    </Page>
  );
}

export default function PipelineDetailPage({ edit = false }: { edit?: boolean }) {
  const rawId = useParams<{ id: string }>().id;
  const id = Number(rawId);
  const valid = /^\d+$/.test(rawId);
  const router = useRouter();
  const p = useFetch<PipelineDetail>(valid ? `/api/ingestion/pipelines/${id}` : null, edit ? 0 : 2000);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [confirmReload, setConfirmReload] = useState(false);
  const [sharing, setSharing] = useState(false);
  const [starting, setStarting] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const startGuard = useRef(false);
  const [tab, setTab] = useState<"runs" | "tables" | "config">("runs");
  const canLoad = useHasPermission("catalog.write"); // running, editing, scheduling and deleting a pipeline all change the catalog; the server answers 403 otherwise

  if (!valid || (p.error && !p.data)) {
    return (
      <Page>
        <PageHeader title="Pipeline not found" breadcrumb={[{ label: "Ingestion pipelines", href: "/ingestion/pipelines" }, { label: `#${rawId}` }]} />
        <EmptyState art="search" title="This pipeline does not exist" description={valid ? p.error : "Pipeline ids are whole numbers."} action={<Button href="/ingestion/pipelines">Back to ingestion pipelines</Button>} />
      </Page>
    );
  }
  if (!p.data) return <DetailSkeleton />;
  const d = p.data;
  if (edit && !d.can_manage) {
    return (
      <Page>
        <PageHeader title={d.name} breadcrumb={[{ label: "Ingestion pipelines", href: "/ingestion/pipelines" }, { label: d.name }]} />
        <EmptyState art="list" title="You cannot edit this pipeline" description={canLoad ? NEEDS_MANAGE : READ_ONLY_REASON} action={<Button href={`/ingestion/pipelines/${id}`}>Back to the pipeline</Button>} />
      </Page>
    );
  }
  if (edit) return d.kind === "upload" ? <UploadEdit pipeline={d} /> : <PipelineForm kind={d.kind} existing={d} />;
  const running = d.running_run_id !== null;
  const last = d.runs[0];
  const Icon = KIND_ICON[d.kind];

  async function call(fn: () => Promise<unknown>, done: string, setBusy?: (b: boolean) => void) {
    setBusy?.(true);
    try { await fn(); toast.success(done); p.reload(); } catch (e) { toast.error(e); }
    finally { setBusy?.(false); }
  }
  const startRun = async () => {
    if (startGuard.current) return;
    startGuard.current = true;
    await call(() => api(`/api/ingestion/pipelines/${id}/run`, { method: "POST" }), "Run started", setStarting);
    startGuard.current = false;
  };
  const waiting = d.runs.map(waitingAttempt).find((a) => a !== null) ?? null;

  const facts: [string, string][] = [
    ["Source", `${KIND_LABEL[d.kind]}: ${sourceSummary(d)}`],
    ["Destination", `${d.target.engine}.${d.target.schema_name}.${d.target.table ?? `${d.target.prefix}*`}`],
    ["Mode", d.target.mode + (d.target.keys.length ? ` on ${d.target.keys.join(", ")}` : "")],
    ["Schedule", describeSchedule(d.schedule)],
    ["Retries", retrySummary(d.retry) + (d.notify_on_retry && d.retry.max_attempts > 1 ? " You are notified on each retry." : "")],
    ["Next run", d.schedule?.enabled && d.next_run_at ? formatDate(d.next_run_at) : "-"],
    ["Created", formatDate(d.created_at)],
    ["Updated", formatDate(d.updated_at)],
  ];
  const th = "sticky top-0 z-[1] h-[var(--row-h)] whitespace-nowrap border-b border-[var(--line)] bg-[var(--bg)] px-3 text-left text-[12px] font-semibold tracking-wide text-[var(--muted)]";

  return (
    <Page>
      <PageHeader icon={<Icon />} iconHue={KIND_HUE[d.kind]} title={d.name} breadcrumb={[{ label: "Ingestion pipelines", href: "/ingestion/pipelines" }, { label: d.name }]}
        description={<span className="flex flex-wrap items-center gap-2">{KIND_LABEL[d.kind]}{last ? `, last run ${timeAgo(last.started_at)}` : ""}{running && <StatusBadge status="running" />}</span>}
        actions={
          <>
            <Button href={d.can_manage ? `/ingestion/pipelines/${id}/edit` : undefined} icon={<Pencil />} disabled={!canLoad || !d.can_manage} title={!canLoad ? READ_ONLY_REASON : d.can_manage ? undefined : NEEDS_MANAGE}>Edit</Button>
            <Button variant="primary" icon={<Play />} disabled={running || !canLoad || !d.can_run} title={!canLoad ? READ_ONLY_REASON : d.can_run ? undefined : NEEDS_RUN} loading={starting} onClick={startRun}>{running ? "Running" : "Run now"}</Button>
            {running && canLoad && <Button icon={<Ban />} disabled={!d.can_run} title={d.can_run ? undefined : NEEDS_RUN} loading={cancelling} onClick={() => call(() => api(`/api/ingestion/pipelines/${id}/cancel`, { method: "POST" }), "Cancel requested", setCancelling)}>Cancel run</Button>}
            <Button icon={<ShieldCheck />} onClick={() => setSharing(true)}>Share</Button>
            <Menu align="end" disabled={!canLoad || !d.can_manage} trigger={<IconButton label={!canLoad ? READ_ONLY_REASON : d.can_manage ? "More actions" : NEEDS_MANAGE} icon={<Ellipsis />} disabled={!canLoad || !d.can_manage} />}
              items={[
                { label: d.schedule?.enabled ? "Pause schedule" : "Resume schedule", icon: <Pause />, disabled: !d.schedule,
                  onSelect: () => call(() => api(`/api/ingestion/pipelines/${id}/schedule`, { method: "PATCH", body: JSON.stringify({ enabled: !d.schedule?.enabled }) }), d.schedule?.enabled ? "Schedule paused" : "Schedule resumed") },
                ...(d.kind === "database" ? [{ label: "Full reload", icon: <RotateCcw />, disabled: running || !d.can_run, onSelect: () => setConfirmReload(true) }] : []),
                { type: "separator" },
                { label: "Delete", icon: <Trash2 />, danger: true, disabled: running, onSelect: () => setConfirmDelete(true) },
              ]} />
          </>
        }
        tabs={<Tabs value={tab} onChange={setTab} tabs={[{ value: "runs", label: "Runs", count: d.runs.length }, ...(d.kind === "database" ? [{ value: "tables" as const, label: "Tables" }] : []), { value: "config", label: "Configuration" }]} />} />

      {waiting && <div className="mb-3"><Notice tone="warn">Attempt {waiting.attempt} failed. Waiting to retry at {formatDate(waiting.retry_at!)}, in <Countdown at={waiting.retry_at!} />.</Notice></div>}
      {tab === "tables" ? (
        <PipelineTables pipelineId={id} running={running} canRun={d.can_run} canLoad={canLoad} />
      ) : tab === "runs" ? (
        d.runs.length === 0 ? (
          <EmptyState art="list" title="This pipeline has not run yet" description="Run it now, or let the schedule start the first run." action={<Button variant="primary" icon={<Play />} disabled={running || !canLoad || !d.can_run} title={!canLoad ? READ_ONLY_REASON : d.can_run ? undefined : NEEDS_RUN} onClick={startRun}>Run now</Button>} />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full border-separate border-spacing-0 text-[13px]">
              <thead><tr><th className={`${th} w-10`}><span className="sr-only">Details</span></th><th className={th}>Status</th><th className={th}>Trigger</th><th className={th}>Started</th><th className={th}>Duration</th><th className={th}>Rows loaded</th><th className={`${th} hidden xl:table-cell`}>Tables</th><th className={th}>Schema changes</th><th className={`${th} hidden xl:table-cell`}>Error</th></tr></thead>
              <tbody>{d.runs.map((r) => <RunRow key={r.id} run={r} canReadOutput={canLoad} />)}</tbody>
            </table>
          </div>
        )
      ) : (
        <div className="max-w-[880px] space-y-6">
          <dl className="grid grid-cols-[140px_minmax(0,1fr)] gap-x-4 gap-y-2 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4 shadow-[var(--shadow-card)]">
            {facts.map(([k, v]) => <div key={k} className="contents"><dt className="text-[var(--muted)]">{k}</dt><dd className="mono break-all">{v}</dd></div>)}
          </dl>
          <Section title="Definition" hint="Secret values are never returned and are shown blank.">
            <pre className="mono max-h-[420px] overflow-auto rounded-lg border border-[var(--line)] bg-[var(--bg)] p-3 text-[12px] leading-5">{JSON.stringify({ name: d.name, kind: d.kind, source: d.source, target: d.target, schedule: d.schedule, retry: d.retry, notify_on_retry: d.notify_on_retry }, null, 2)}</pre>
          </Section>
        </div>
      )}
      {confirmDelete && (
        <ConfirmDialog title="Delete pipeline" message={`Delete "${d.name}" and its run history? Tables it already loaded are kept.`} confirmLabel="Delete"
          onConfirm={async () => { await api(`/api/ingestion/pipelines/${id}`, { method: "DELETE" }); toast.success("Pipeline deleted", { description: d.name }); router.push("/ingestion/pipelines"); }} onCancel={() => setConfirmDelete(false)} />
      )}
      {confirmReload && (
        <ConfirmDialog title="Full reload" message={`Read every table of "${d.name}" again from the source and rebuild its target table. Rows that are no longer in the source disappear from the target. Readers keep seeing the old table until the new one is ready.`}
          confirmLabel="Start full reload"
          onConfirm={async () => { await api(`/api/ingestion/pipelines/${id}/run`, { method: "POST", body: JSON.stringify({ full_reload: true }) }); toast.success("Full reload started"); setConfirmReload(false); p.reload(); }}
          onCancel={() => setConfirmReload(false)} />
      )}
      {sharing && <ObjectAccessDialog open kind="ingestion-pipeline" objectId={String(d.id)} title={d.name} canEdit={d.can_manage} onClose={() => setSharing(false)} onChanged={() => p.reload()} />}
    </Page>
  );
}

/** Uploads keep their files and column choices. Only the name, destination, schedule and retries change here. */
function UploadEdit({ pipeline }: { pipeline: PipelineDetail }) {
  const router = useRouter();
  const [name, setName] = useState(pipeline.name);
  const [target, setTarget] = useState<Target>(pipeline.target.mode === "create" ? { ...pipeline.target, mode: "replace" } : pipeline.target);
  const [schedule, setSchedule] = useState<Schedule | null>(pipeline.schedule);
  const [retry, setRetry] = useState<RetryPolicy>(pipeline.retry ?? DEFAULT_RETRY);
  const [notify, setNotify] = useState(pipeline.notify_on_retry ?? false);
  const [saving, setSaving] = useState(false);
  const { check, error: checkError } = useTargetCheck(target);
  const note = targetNote(target, check, checkError);
  const cols = (pipeline.source.columns as { name: string; include: boolean }[]).filter((c) => c.include).map((c) => c.name);
  const problem = nameProblem("Schema", target.schema_name) ?? nameProblem("Table", target.table) ?? (note?.tone === "err" ? note.text : null)
    ?? (!name.trim() ? "Enter a pipeline name" : target.mode === "merge" && target.keys.length === 0 ? "Choose the key columns for merge" : (retryErrors(retry)[0] ?? null));

  async function save() {
    setSaving(true);
    try {
      await api(`/api/ingestion/pipelines/${pipeline.id}`, { method: "PUT", body: JSON.stringify({ name: name.trim(), source: pipeline.source, target, schedule, retry, notify_on_retry: notify }) });
      toast.success("Pipeline saved", { description: name.trim() });
      router.push(`/ingestion/pipelines/${pipeline.id}`);
    } catch (e) { toast.error(e); setSaving(false); }
  }

  return (
    <Page>
      <PageHeader icon={<Pencil />} iconHue={KIND_HUE.upload} title={`Edit ${pipeline.name}`} breadcrumb={[{ label: "Ingestion pipelines", href: "/ingestion/pipelines" }, { label: pipeline.name, href: `/ingestion/pipelines/${pipeline.id}` }, { label: "Edit" }]} />
      <div className="max-w-[880px] space-y-4">
        <Section title="Pipeline"><Field label="Name"><Input value={name} onChange={(e) => setName(e.target.value)} wrapperClassName="w-full max-w-[420px]" /></Field></Section>
        <Section title="Source" hint="The uploaded files and column choices are fixed. Upload again to change them."><div className="mono">{String(pipeline.source.filename)}</div></Section>
        <Section title="Destination"><TargetPicker kind="upload" allowCreate={false} value={target} onChange={setTarget} columns={cols} check={check} checkError={checkError} /></Section>
        <Section title="Schedule"><SchedulePicker value={schedule} onChange={setSchedule} /></Section>
        <RetrySection retry={retry} onRetry={setRetry} notify={notify} onNotify={setNotify} />
        <div className="flex items-center justify-end gap-3 pb-6">
          {problem && <span className="text-[var(--muted)]">{problem}</span>}
          <Button variant="link" href={`/ingestion/pipelines/${pipeline.id}`}>Cancel</Button>
          <Button variant="primary" disabled={!!problem || saving} loading={saving} onClick={save}>Save</Button>
        </div>
      </div>
    </Page>
  );
}
