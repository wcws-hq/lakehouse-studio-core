// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useState, type ReactNode } from "react";
import { Inbox, KeyRound, Pencil, Plus, RefreshCw, Trash2, TriangleAlert, Webhook, Zap } from "lucide-react";
import { Badge, Button, Dialog, EmptyState, Field, IconButton, IconTile, Input, Select, Skeleton, Table, toast, type BadgeTone, type Column, type Hue } from "@/components/shell";
import { ConfirmDialog } from "./Dialogs";
import type { RepoCtx } from "./ctx";
import type { Delivery, JobOption, Trigger, WebhookInfo } from "./types";
import { CopyButton, ErrorBox, GIT_WRITE_REASON, fullTime, get, relTime, send, useLoad, qs } from "./ui";
import { api } from "@/app/lib";

const PROVIDERS = [["github", "GitHub"], ["gitlab", "GitLab"], ["generic", "Generic"]] as const;
const OUTCOME: Record<Delivery["outcome"], BadgeTone> = { accepted: "ok", ignored: "neutral", rejected: "err", replay: "warn" };

function RunLink({ runId }: { runId: number }) {
  const run = useLoad(`run:${runId}`, () => api<{ job_id: number }>(`/api/jobs/runs/${runId}`));
  if (run.data) return <Link href={`/jobs/${run.data.job_id}/runs/${runId}`} className="text-[var(--link)] hover:underline">Run {runId}</Link>;
  return <span className="text-[var(--muted)]" title={run.error ?? undefined}>Run {runId}</span>;
}

function TriggerDialog({ repoId, jobs, initial, onClose, onSaved }: { repoId: string; jobs: JobOption[]; initial?: Trigger; onClose: () => void; onSaved: () => void }) {
  const [job, setJob] = useState(initial ? String(initial.job_id) : "");
  const [branches, setBranches] = useState(initial?.branches.join(", ") ?? "");
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    if (!job || busy) return;
    setBusy(true);
    try {
      await send("PUT", `/repos/${repoId}/triggers/${job}`, { branches: branches.split(",").map((b) => b.trim()).filter(Boolean), enabled: initial?.enabled ?? true });
      onSaved();
      onClose();
    } catch (e) { toast.error(e); setBusy(false); }
  };
  return (
    <Dialog title={initial ? "Edit trigger" : "Add trigger"} onClose={onClose} width={520} description="Run a job when a push to the repository arrives." footer={<>
      <Button onClick={onClose} disabled={busy}>Cancel</Button>
      <Button variant="primary" loading={busy} disabled={!job} onClick={submit}>{initial ? "Save" : "Add trigger"}</Button>
    </>}>
      <form className="flex flex-col gap-3" onSubmit={(e) => { e.preventDefault(); submit(); }}>
        <Field label="Job" required>
          <Select value={job} onChange={setJob} disabled={!!initial} className="w-full" placeholder={jobs.length ? "Select a job" : "No jobs exist yet"} options={jobs.map((j) => ({ value: String(j.id), label: j.name }))} />
        </Field>
        <Field label="Branches" hint="Comma separated names or patterns, for example main, release/*. Leave empty to run on every branch.">
          <Input value={branches} onChange={(e) => setBranches(e.target.value)} placeholder="main, release/*" wrapperClassName="w-full" />
        </Field>
      </form>
    </Dialog>
  );
}

function Section({ icon, hue, title, hint, action, flush, children }: { icon: ReactNode; hue: Hue; title: string; hint: string; action?: ReactNode; flush?: boolean; children: ReactNode }) {
  return (
    <section className="overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--surface-1)] shadow-[var(--shadow-card)]">
      <header className="flex items-center gap-3 border-b border-[var(--line)] bg-[var(--raised)] px-4 py-3">
        <IconTile icon={icon} hue={hue} size="md" />
        <div className="min-w-0 flex-1">
          <h2 className="text-[15px] font-semibold leading-5">{title}</h2>
          <p className="text-[12px] text-[var(--muted)]">{hint}</p>
        </div>
        {action}
      </header>
      <div className={flush ? "" : "p-4"}>{children}</div>
    </section>
  );
}

export default function WebhooksTab({ ctx }: { ctx: RepoCtx }) {
  const { id, canChange } = ctx;
  const why = canChange ? undefined : GIT_WRITE_REASON;
  const hook = useLoad(`hook:${id}`, () => get<WebhookInfo>(`/repos/${id}/webhook`));
  const triggers = useLoad(`triggers:${id}`, () => get<{ items: Trigger[] }>(`/triggers${qs({ repo_id: id })}`).then((r) => r.items));
  const deliveries = useLoad(`deliveries:${id}`, () => get<{ items: Delivery[] }>(`/repos/${id}/deliveries${qs({ limit: 50 })}`).then((r) => r.items), { interval: 10000 });
  const jobs = useLoad("hook-jobs", () => api<JobOption[] | { items: JobOption[] }>("/api/jobs").then((r) => (Array.isArray(r) ? r : r.items)));
  const [dialog, setDialog] = useState<"add" | Trigger | null>(null);
  const [removing, setRemoving] = useState<Trigger | null>(null);
  const [rotating, setRotating] = useState(false);
  const [secret, setSecret] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);

  const toggle = async (t: Trigger) => {
    try { await send("PUT", `/repos/${id}/triggers/${t.job_id}`, { branches: t.branches, enabled: !t.enabled }); triggers.reload(); toast.success(`Trigger ${t.enabled ? "disabled" : "enabled"} for ${t.job_name}`); }
    catch (e) { toast.error(e); }
  };

  const refresh = async () => {
    setRefreshing(true);
    deliveries.reload();
    triggers.reload();
    hook.reload();
    window.setTimeout(() => setRefreshing(false), 600);
  };

  const triggerCols: Column<Trigger>[] = [
    { key: "job", header: "Job", width: "32%", cell: (t) => <Link href={`/jobs/${t.job_id}`} className="font-semibold text-[var(--link)] hover:underline">{t.job_name}</Link> },
    { key: "branches", header: "Branches", cell: (t) => t.branches.length ? <span className="inline-flex flex-wrap gap-1">{t.branches.map((b) => <Badge key={b} className="font-mono">{b}</Badge>)}</span> : <span className="text-[var(--muted)]">All branches</span> },
    { key: "enabled", header: "Enabled", width: "110px", cell: (t) => (
      <label className="inline-flex cursor-pointer items-center gap-2" title={why}><input type="checkbox" checked={t.enabled} disabled={!canChange} onChange={() => toggle(t)} aria-label={`Enable trigger for ${t.job_name}`} className="size-4 accent-[var(--accent)]" />{t.enabled ? "On" : "Off"}</label>
    ) },
    { key: "actions", header: "", width: "72px", align: "right", cell: (t) => (
      <span className="inline-flex gap-1">
        <IconButton label={`Edit trigger for ${t.job_name}`} icon={<Pencil />} size="sm" disabled={!canChange} title={why} onClick={() => setDialog(t)} />
        <IconButton label={`Delete trigger for ${t.job_name}`} icon={<Trash2 />} size="sm" disabled={!canChange} title={why} onClick={() => setRemoving(t)} />
      </span>
    ) },
  ];

  const deliveryCols: Column<Delivery>[] = [
    { key: "time", header: "Received", width: "12%", cell: (d) => <span title={fullTime(d.received_at)}>{relTime(d.received_at)}</span> },
    { key: "provider", header: "Provider", width: "9%", cell: (d) => d.provider },
    { key: "event", header: "Event", width: "8%", cell: (d) => d.event ?? <span className="text-[var(--muted)]">None</span> },
    { key: "branch", header: "Branch", width: "12%", cell: (d) => d.branch ? <span className="font-mono" title={d.branch}>{d.branch}</span> : <span className="text-[var(--muted)]">None</span> },
    { key: "sha", header: "Commit", width: "9%", cell: (d) => d.sha ? <span className="font-mono" title={d.sha}>{d.sha.slice(0, 7)}</span> : <span className="text-[var(--muted)]">None</span> },
    { key: "pusher", header: "Pusher", width: "10%", cell: (d) => d.pusher ?? <span className="text-[var(--muted)]">Unknown</span> },
    { key: "outcome", header: "Outcome", width: "10%", cell: (d) => <Badge tone={OUTCOME[d.outcome]}>{d.outcome}</Badge> },
    { key: "detail", header: "Detail", cell: (d) => <span title={d.detail ?? undefined}>{d.detail}</span> },
    { key: "runs", header: "Runs", width: "13%", cell: (d) => d.runs.length ? <span className="inline-flex flex-wrap gap-2">{d.runs.map((r) => <RunLink key={r} runId={r} />)}</span> : <span className="text-[var(--muted)]">None</span> },
  ];

  return (
    <div className="h-full overflow-auto">
      <div className="flex flex-col gap-5 pb-6">
        <Section icon={<Webhook />} hue="blue" title="Receiver URLs" hint="Point the push webhook of your Git provider at one of these URLs and sign it with the secret. Pushes can then run jobs."
          action={<Button icon={<RefreshCw />} loading={refreshing} onClick={refresh}>Refresh</Button>}>
          {hook.error && <ErrorBox onRetry={hook.reload}>{hook.error}</ErrorBox>}
          {!hook.data && !hook.error && (
            <div role="status" aria-label="Loading webhook details" className="flex flex-col gap-4">
              {PROVIDERS.map(([key]) => <div key={key} className="flex flex-col gap-2"><Skeleton className="h-3.5 w-20" /><Skeleton className="h-8 w-full" /></div>)}
            </div>
          )}
          {hook.data && (
            <div className="flex flex-col gap-4">
              {PROVIDERS.map(([key, label]) => (
                <div key={key} className="flex flex-col gap-1">
                  <span className="font-semibold">{label}</span>
                  <div className="flex items-center gap-1">
                    <Input readOnly value={hook.data!.urls[key]} aria-label={`${label} webhook URL`} wrapperClassName="min-w-0 flex-1" className="font-mono text-[12px]" onFocus={(e) => e.currentTarget.select()} />
                    <CopyButton text={hook.data!.urls[key]} label={`Copy ${label} URL`} what="URL" />
                  </div>
                  <span className="text-[12px] text-[var(--muted)]">{hook.data!.headers[key]}</span>
                </div>
              ))}
              <div className="flex items-center gap-3 rounded-lg border border-[var(--accent-5-line)] bg-[var(--accent-5-bg)] px-3 py-2.5">
                <IconTile icon={<KeyRound />} hue="amber" size="sm" />
                <span className="font-semibold">Secret</span>
                <span className="font-mono text-[var(--muted)]">{hook.data.secret_hint}</span>
                <Button className="ml-auto" disabled={!canChange} title={why} onClick={() => setRotating(true)}>Rotate secret</Button>
              </div>
            </div>
          )}
        </Section>

        <Section flush icon={<Zap />} hue="violet" title="Run on push" hint="Start a job when a push arrives on a matching branch."
          action={<Button variant="primary" icon={<Plus />} disabled={!jobs.data || !canChange} title={why} onClick={() => setDialog("add")}>Add trigger</Button>}>
          {jobs.error && <div className="p-4"><ErrorBox onRetry={jobs.reload}>{jobs.error}</ErrorBox></div>}
          <Table columns={triggerCols} rows={triggers.data ?? []} rowKey={(t) => String(t.id)} loading={triggers.loading}
            error={triggers.error ? <ErrorBox onRetry={triggers.reload}>{triggers.error}</ErrorBox> : undefined}
            empty={<EmptyState art="list" compact title="No triggers" description="Add a trigger to run a job when a push arrives on a matching branch." />} />
        </Section>

        <Section flush icon={<Inbox />} hue="cyan" title="Deliveries" hint="Webhook calls from your Git provider. Refreshes every 10 seconds.">
          <Table columns={deliveryCols} rows={deliveries.data ?? []} rowKey={(d) => String(d.id)} loading={deliveries.loading}
            error={deliveries.error ? <ErrorBox onRetry={deliveries.reload}>{deliveries.error}</ErrorBox> : undefined}
            empty={<EmptyState art="search" compact title="No deliveries yet" description="Webhook calls from your Git provider show up here, including the ones that were rejected." />} />
        </Section>
      </div>

      {dialog && jobs.data && (
        <TriggerDialog repoId={id} jobs={jobs.data} initial={dialog === "add" ? undefined : dialog} onClose={() => setDialog(null)} onSaved={() => { triggers.reload(); toast.success("Trigger saved"); }} />
      )}
      {removing && (
        <ConfirmDialog title="Delete trigger" action="Delete" danger onClose={() => setRemoving(null)}
          onConfirm={async () => { await send("DELETE", `/repos/${id}/triggers/${removing.job_id}`); triggers.reload(); toast.success("Trigger deleted"); }}>
          Stop running {removing.job_name} on pushes to this repository?
        </ConfirmDialog>
      )}
      {rotating && (
        <ConfirmDialog title="Rotate secret" action="Rotate secret" danger onClose={() => setRotating(false)}
          onConfirm={async () => { const r = await send<{ secret: string }>("POST", `/repos/${id}/webhook/rotate`); setSecret(r.secret); hook.reload(); toast.success("Webhook secret rotated"); }}>
          Create a new webhook secret? Webhooks that still use the old secret are rejected until you update them.
        </ConfirmDialog>
      )}
      {secret && (
        <Dialog title="New webhook secret" onClose={() => setSecret(null)} width={520} dismissOnBackdrop={false}
          footer={<Button variant="primary" onClick={() => setSecret(null)}>Done</Button>}>
          <div className="flex flex-col gap-3">
            <div className="flex items-start gap-2 rounded border border-[var(--warn)] bg-[var(--warn-bg)] px-3 py-2"><TriangleAlert size={16} className="mt-0.5 shrink-0 text-[var(--warn)]" />Copy this secret now. It will not be shown again.</div>
            <div className="flex items-center gap-1">
              <Input readOnly value={secret} aria-label="New webhook secret" wrapperClassName="min-w-0 flex-1" className="font-mono text-[12px]" onFocus={(e) => e.currentTarget.select()} />
              <CopyButton text={secret} label="Copy secret" what="Secret" />
            </div>
          </div>
        </Dialog>
      )}
    </div>
  );
}
