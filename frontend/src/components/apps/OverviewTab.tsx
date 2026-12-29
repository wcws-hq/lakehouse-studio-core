// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState, type ReactNode } from "react";
import { ExternalLink, Play, RefreshCw, Rocket } from "lucide-react";
import { API } from "@/app/lib";
import { Badge, Button, EmptyState, Spinner, Table, type Column } from "@/components/shell";
import { OwnerChip } from "@/components/workspace/BrowserShared";
import { ErrorBanner, formatDate } from "@/components/workspace/ui";
import { BUILD_APPS_REASON, useCanBuildApps } from "./hooks";
import { ComputeStatus, Framework, formatUptime } from "./parts";
import { KIND_LABEL, type AppInfo, type Deployment } from "./types";

/** Seconds after which a starting app is reported as slow: the process is alive but has not answered yet. */
const SLOW_START_SECONDS = 30;

function useSecondsSince(startedAt: number | null): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (startedAt == null) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [startedAt]);
  return startedAt == null ? 0 : Math.max(0, Math.floor((now - startedAt) / 1000));
}

function Preview({ app, busy, onAction }: { app: AppInfo; busy: boolean; onAction: (a: "start" | "restart") => void }) {
  const [reloadKey, setReloadKey] = useState(0);
  const canBuild = useCanBuildApps();
  const waited = useSecondsSince(app.status === "starting" ? app.started_at : null);
  return (
    <section className="min-w-0 flex-1">
      <div className="overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--panel)] shadow-[var(--shadow-card)]">
        <div className="flex h-10 items-center gap-3 border-b border-[var(--divider)] bg-[var(--surface-3)] px-3">
          <span aria-hidden className="flex gap-1.5"><i className="size-2.5 rounded-full bg-[var(--accent-6)]" /><i className="size-2.5 rounded-full bg-[var(--accent-5)]" /><i className="size-2.5 rounded-full bg-[var(--accent-4)]" /></span>
          <span className="mono min-w-0 flex-1 truncate rounded-md bg-[var(--surface-1)] px-2.5 py-1 text-[12px] text-[var(--muted)]">{app.direct_url ?? "Not running"}</span>
          {app.status === "running" && <Button size="sm" icon={<RefreshCw />} onClick={() => setReloadKey((n) => n + 1)}>Reload</Button>}
        </div>
        <div className="h-[calc(100vh-380px)] min-h-[400px]">
          {app.status === "running" && (
            <iframe key={`${app.started_at}-${reloadKey}`} src={`${API}${app.proxy_path}`} title={`${app.name} preview`} className="h-full w-full border-0 bg-[Canvas] [color-scheme:light]" />
          )}
          {app.status === "starting" && (
            <div role="status" className="grid h-full place-items-center px-6 text-center text-[var(--muted)]">
              <div>
                <div className="mb-3 flex justify-center"><Spinner size={22} /></div>
                <div className="font-medium text-[var(--text)]">Starting {app.name}</div>
                <div className="mt-1">Waiting for the app to answer on port {app.port}. This usually takes a few seconds.</div>
                {waited >= SLOW_START_SECONDS && (
                  <div className="mt-3 text-[var(--warn)]">Still waiting after {waited} seconds. The process is running but has not answered yet. The Logs tab shows what it is doing.</div>
                )}
              </div>
            </div>
          )}
          {(app.status === "stopped" || app.status === "crashed") && (
            <EmptyState className="h-full" art="list" title={app.status === "crashed" ? "The app stopped unexpectedly" : "The app is not running"}
              description={!app.can_manage ? "Ask someone with Can manage on this app to start it." : !canBuild ? "Starting an app needs the apps.create permission." : app.status === "crashed" ? "Check the Logs tab for the error, fix the source, then start it again." : "Start it to see a live preview here."}
              action={app.can_manage ? <Button variant="primary" icon={<Play />} onClick={() => onAction("start")} disabled={busy || !canBuild} title={canBuild ? undefined : BUILD_APPS_REASON}>Start app</Button> : undefined} />
          )}
        </div>
      </div>
    </section>
  );
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[104px_minmax(0,1fr)] gap-2 border-b border-[var(--divider)] py-2 last:border-0">
      <dt className="text-[var(--muted)]">{label}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </div>
  );
}

function sourceLabel(app: AppInfo): ReactNode {
  if (!app.git) return "Workspace files";
  const ref = app.git.ref ?? "default branch";
  return <span className="mono text-[12px]">{app.git.url.replace(/^https?:\/\//, "")} @ {ref}{app.git.commit ? ` (${app.git.commit.slice(0, 7)})` : ""}</span>;
}

const DEPLOY_TONE = { succeeded: "ok", failed: "err", deploying: "warn" } as const;

function duration(d: Deployment): string {
  if (!d.finished_at) return "-";
  const s = Math.max(0, Math.round((d.finished_at - d.created_at) / 1000));
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`;
}

export function OverviewTab({ app, busy, onAction, deployments, deploymentsError }:
  { app: AppInfo; busy: boolean; onAction: (a: "start" | "restart") => void; deployments: Deployment[] | null; deploymentsError: string | null }) {
  const columns: Column<Deployment>[] = [
    { key: "id", header: "Deployment ID", width: "130px", cell: (d) => <span className="mono text-[12px]">{d.id}</span> },
    { key: "status", header: "Status", width: "118px", cell: (d) => <Badge tone={DEPLOY_TONE[d.status]} dot>{d.status === "succeeded" ? "Succeeded" : d.status === "failed" ? "Failed" : "Deploying"}</Badge> },
    { key: "source", header: "Source", width: "130px", cell: (d) => (d.source === "git" ? "Git repository" : "Workspace files") },
    { key: "commit", header: "Commit", width: "84px", cell: (d) => (d.commit_sha ? <span className="mono text-[12px]">{d.commit_sha.slice(0, 7)}</span> : "-") },
    { key: "created", header: "Started", width: "172px", cell: (d) => <span className="text-[var(--muted)]">{formatDate(d.created_at)}</span> },
    { key: "duration", header: "Duration", width: "84px", cell: duration },
    { key: "error", header: "Details", cell: (d) => (d.error ? <span title={d.error} className="text-[var(--err)]">{d.error}</span> : "") },
  ];

  return (
    <div>
      <div className="flex gap-6 max-lg:flex-col">
        <Preview app={app} busy={busy} onAction={onAction} />
        <aside className="w-[320px] shrink-0 max-lg:w-full">
          <div className="rounded-xl border border-[var(--line)] bg-[var(--panel)] p-4 shadow-[var(--shadow-card)]">
            <h3 className="mb-1 text-[12px] font-semibold uppercase tracking-[0.06em] text-[var(--muted)]">About this app</h3>
            <dl>
              <Row label="Status"><ComputeStatus status={app.status} /></Row>
              <Row label="App URL">
                {app.status === "running"
                  ? <a href={`${API}${app.proxy_path}`} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-[var(--link)] hover:underline">Open app<ExternalLink size={14} /></a>
                  : <span className="text-[var(--muted)]">Available while the app runs</span>}
              </Row>
              <Row label="Framework"><Framework kind={app.kind} /></Row>
              <Row label="Source">{sourceLabel(app)}</Row>
              <Row label="Created by"><OwnerChip name={app.created_by} /></Row>
              <Row label="Created">{formatDate(app.created_at)}</Row>
              <Row label="Last updated">{formatDate(app.updated_at)}</Row>
              {app.status === "running" && <Row label="Port"><span className="tnum">{app.port}</span></Row>}
              {app.status === "running" && <Row label="Uptime"><span className="tnum">{formatUptime(app.uptime_seconds)}</span></Row>}
              <Row label="Resources">{app.resources.length === 0 ? <span className="text-[var(--muted)]">None</span> : <span className="flex flex-wrap gap-1">{app.resources.map((r) => <Badge key={r.key} tone="info">{r.key}</Badge>)}</span>}</Row>
            </dl>
          </div>
          <p className="mt-3 text-[12px] text-[var(--muted)]">{KIND_LABEL[app.kind]} app running as a local process.</p>
        </aside>
      </div>

      <h3 className="mb-2 mt-8 flex items-center gap-2 text-[16px] font-semibold leading-6"><Rocket size={16} className="text-[var(--accent-text)]" />Deployments</h3>
      <ErrorBanner message={deploymentsError && !deployments ? deploymentsError : null} />
      <Table columns={columns} rows={deployments ?? []} rowKey={(d) => d.id} loading={deployments === null && !deploymentsError}
        empty={<EmptyState compact art="list" title="No deployments yet" description={`Use Deploy to publish this app${app.git ? " from its repository" : ""}.`} />} />
    </div>
  );
}
