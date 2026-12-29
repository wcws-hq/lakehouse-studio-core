// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type ReactNode } from "react";
import Link from "next/link";
import { ArrowRight, Boxes, Database, HardDrive, KeyRound, Play, Plug, RotateCcw, Server, Square, Tag, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { fmtBytes, useFetch } from "@/components/admin/ui";
import { Badge, Button, Skeleton, toast, type BadgeTone } from "@/components/shell";
import ConfirmDialog from "@/components/compute/ConfirmDialog";
import FetchNotice from "./FetchNotice";
import { CopyField, EngineStatus, Panel, Rows, StatCard } from "@/components/compute/ui";
import { NEEDS_MANAGE, useInstance } from "./context";
import TypedConfirm from "./TypedConfirm";
import type { BackupsSummary, ConnectSummary, DataApiSummary, ExtensionsSummary, Overview, Tool } from "./types";

type Action = "start" | "stop" | "restart";
const DONE: Record<Action, string> = { start: "PostgreSQL started", stop: "PostgreSQL stopped", restart: "PostgreSQL restarted" };
const HOURS_PER_DAY = 24;

function ago(hours: number | null): string {
  if (hours == null) return "never";
  if (hours < 1) return "less than an hour ago";
  return hours < HOURS_PER_DAY ? `${Math.round(hours)} h ago` : `${Math.round(hours / HOURS_PER_DAY)} d ago`;
}

function FeatureCard({ title, href, icon, tone, status, lines }: { title: string; href: string; icon: ReactNode; tone: BadgeTone; status: string; lines: ReactNode[] }) {
  return (
    <Link href={href} className="group flex min-w-0 flex-col gap-2 rounded-lg border border-[var(--line)] bg-[var(--panel)] p-4 shadow-[var(--shadow-card)] transition-colors hover:border-[var(--accent)]">
      <div className="flex items-center gap-2">
        <span className="text-[var(--muted)] [&_svg]:size-4" aria-hidden>{icon}</span>
        <h3 className="flex-1 text-[14px] font-semibold">{title}</h3>
        <Badge tone={tone} dot>{status}</Badge>
      </div>
      <ul className="flex flex-col gap-0.5 text-[13px] text-[var(--muted)]">{lines.map((l, i) => <li key={i} className="truncate">{l}</li>)}</ul>
      <span className="mt-auto flex items-center gap-1 pt-1 text-[12px] text-[var(--accent-text)]">Open <ArrowRight size={12} className="transition-transform group-hover:translate-x-0.5" aria-hidden /></span>
    </Link>
  );
}

function ToolRow({ tool }: { tool: Tool }) {
  return (
    <div className="flex flex-wrap items-start gap-3 py-2.5 first:pt-0 last:pb-0">
      <div className="min-w-0 flex-1 basis-[220px]">
        <div className="flex items-center gap-2"><span className="font-medium">{tool.label}</span><Badge tone={tool.found ? "ok" : "warn"} dot>{tool.found ? `Found${tool.version ? ` ${tool.version}` : ""}` : "Not installed"}</Badge></div>
        <p className="text-[12px] text-[var(--muted)]">Used for {tool.purpose}.</p>
        {!tool.found && (
          <p className="mt-1 text-[12px]">
            <span className="mono">{tool.install.macos}</span> on macOS, <span className="mono">{tool.install.ubuntu}</span> on Ubuntu.{tool.install.note && ` ${tool.install.note}`}
          </p>
        )}
      </div>
      {tool.path && <span className="mono max-w-full truncate text-[12px] text-[var(--muted)] sm:max-w-[320px]" title={tool.path}>{tool.path}</span>}
    </div>
  );
}

export default function OverviewTab() {
  const lb = useInstance();
  const ov = useFetch<Overview>(`/api/lakebase/${lb.ref}/overview`, 5000);
  const caps = lb.instance?.capabilities;
  const ext = useFetch<ExtensionsSummary>(caps?.extensions.available ? `/api/lakebase/${lb.ref}/extensions/summary` : null, 15000);
  const dataApi = useFetch<DataApiSummary>(caps?.data_api.available ? `/api/lakebase/${lb.ref}/data-api/summary` : null, 15000);
  const backups = useFetch<BackupsSummary>(caps?.backups.available ? `/api/lakebase/${lb.ref}/backups/summary` : null, 15000);
  const connect = useFetch<ConnectSummary>(caps?.connect.available ? `/api/lakebase/${lb.ref}/connect/summary` : null, 15000);
  const [busy, setBusy] = useState<Action | null>(null);
  const [dialog, setDialog] = useState<"restart" | "delete" | null>(null);
  const d = ov.data;

  async function act(action: Action) {
    if (busy) return;
    setBusy(action);
    try {
      await api(`/api/lakebase/${lb.ref}/${action}`, { method: "POST" });
      toast.success(DONE[action]);
      ov.reload();
      lb.reload();
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(null);
    }
  }

  const failed = ov.error ?? ext.error ?? dataApi.error ?? backups.error ?? connect.error;
  const retry = () => { ov.reload(); ext.reload(); dataApi.reload(); backups.reload(); connect.reload(); lb.reload(); };
  const waiting = (f: { error: string | null }) => (f.error ? "Could not load" : "Loading");
  if (!d) {
    if (ov.error) return <FetchNotice error={ov.error} stale={false} what="this instance" onRetry={retry} />;
    return (
      <div role="status" aria-label="Loading" className="flex flex-col gap-4">
        <Skeleton className="h-20 w-full" />
        <div className="grid grid-cols-4 gap-3">{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-[68px]" />)}</div>
        <Skeleton className="h-40 w-full" />
      </div>
    );
  }
  const remote = d.kind === "remote";
  const connectionString = `postgresql://${d.user}@${d.host}:${d.port}/${d.database}`;
  return (
    <div className="flex flex-col gap-4">
      <FetchNotice error={failed} stale what="this instance" onRetry={retry} />
      <section className="flex flex-wrap items-center gap-4 rounded-lg border border-[var(--line)] bg-[var(--panel)] p-4 shadow-[var(--panel-glow,var(--shadow-card))]">
        <div className="min-w-0 flex-1 basis-[220px]">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <h2 className="text-[16px] font-semibold leading-6">{d.label}</h2>
            <EngineStatus status={d.status} />
            {d.kind === "clone" && <Badge tone="info">Clone</Badge>}
          </div>
          <p className="mt-1 text-[var(--muted)]">{d.detail}</p>
        </div>
        <div className="flex items-center gap-2">
          {d.can_lifecycle && !remote && d.status !== "ready" && d.status !== "restoring" && <Button variant="primary" icon={<Play />} loading={busy === "start"} disabled={!lb.canManage || busy !== null || d.status === "unavailable"} title={lb.canManage ? undefined : NEEDS_MANAGE} onClick={() => act("start")}>Start</Button>}
          {d.can_lifecycle && !remote && d.status === "ready" && <Button icon={<RotateCcw />} loading={busy === "restart"} disabled={!lb.canManage || busy !== null} title={lb.canManage ? undefined : NEEDS_MANAGE} onClick={() => setDialog("restart")}>Restart</Button>}
          {d.can_lifecycle && !remote && d.status === "ready" && <Button icon={<Square className="size-3! fill-current" />} loading={busy === "stop"} disabled={!lb.canManage || busy !== null} title={lb.canManage ? undefined : NEEDS_MANAGE} onClick={() => act("stop")}>Stop</Button>}
          {d.kind === "clone" && <Button variant="danger" icon={<Trash2 />} disabled={!lb.canManage || busy !== null || d.status === "restoring"} title={lb.canManage ? undefined : NEEDS_MANAGE} onClick={() => setDialog("delete")}>Delete clone</Button>}
        </div>
      </section>
      <div className="grid grid-cols-[repeat(auto-fit,minmax(200px,1fr))] gap-3">
        <StatCard icon={<Tag />} hue="blue" label="Version" value={d.version ?? "None"} />
        <StatCard icon={<Server />} hue="violet" label="Mode" value={d.managed ? "Managed" : remote ? "Worker host" : "External"} hint={d.managed ? "Local cluster" : remote ? "Over SSH" : "Remote server"} />
        <StatCard icon={<HardDrive />} hue="emerald" label="Total size" value={d.size_bytes == null ? "None" : fmtBytes(d.size_bytes)} hint={`${d.databases.length} databases`} />
        <StatCard icon={<Plug />} hue="cyan" label="Connections" value={d.connections == null ? "None" : d.connections} hint={d.max_connections == null ? undefined : `of ${d.max_connections} allowed`} />
      </div>
      <div className="grid grid-cols-[repeat(auto-fit,minmax(240px,1fr))] gap-3">
        <FeatureCard title="Extensions" href="/compute/postgres/extensions" icon={<Boxes />} tone={ext.data?.restart_required ? "warn" : "neutral"}
          status={!ext.data ? "Not checked" : !ext.data.available ? "Not available" : ext.data.restart_required ? "Restart needed" : "Ready"}
          lines={ext.data ? [ext.data.available ? `${ext.data.installed} installed, ${ext.data.available_count} available` : ext.data.detail] : [caps?.extensions.reason ?? waiting(ext)]} />
        <FeatureCard title="Data API" href="/compute/postgres/data-api" icon={<Database />} tone={dataApi.data?.state === "running" ? "ok" : "neutral"} status={dataApi.data ? (dataApi.data.enabled ? dataApi.data.state : "Off") : "Not available"}
          lines={dataApi.data ? [dataApi.data.available ? (dataApi.data.exposed_schemas.length ? `Exposes ${dataApi.data.exposed_schemas.join(", ")}` : "No schema exposed") : dataApi.data.detail] : [caps?.data_api.reason ?? waiting(dataApi)]} />
        <FeatureCard title="Backups and recovery" href="/compute/postgres/backups" icon={<HardDrive />} tone={backups.data?.archiving ? "ok" : "neutral"} status={backups.data ? (backups.data.archiving ? "Archiving" : "Off") : "Not available"}
          lines={backups.data ? (backups.data.available ? [`Last backup ${ago(backups.data.age_hours)}`, backups.data.repo_bytes != null ? `Repository ${fmtBytes(backups.data.repo_bytes)}` : backups.data.last_ok_at ? "Repository size not measured yet" : "No repository yet"] : [backups.data.detail]) : [caps?.backups.reason ?? waiting(backups)]} />
        <FeatureCard title="Connect" href="/compute/postgres/connect" icon={<KeyRound />} tone={connect.data?.state === "running" ? "ok" : "neutral"} status={connect.data ? (connect.data.enabled ? connect.data.state : "Off") : "Not available"}
          lines={connect.data ? (connect.data.available ? [connect.data.bind ? `${connect.data.bind}:${connect.data.port}` : "Not listening", `${connect.data.credentials} credentials${connect.data.tls_required ? ", TLS required" : ""}`] : [connect.data.detail]) : [caps?.connect.reason ?? waiting(connect)]} />
      </div>
      <Panel title="Connection" description="The server this application connects to as its administrator. Other people connect through the Connect tab, with their own credentials.">
        <div className="flex flex-col gap-3">
          <Rows rows={[["Host", d.host ?? "None"], ["Port", d.port ?? "None"], ["Database", d.database ?? "None"], ["Administrator role", d.user ?? "None"],
            ["Started", d.started_at ?? "Not running"], ["Data directory", d.data_directory ?? "On the worker host"]]} />
          <CopyField noun="connection string" label="Connection string (no password)" value={connectionString} />
        </div>
      </Panel>
      {d.tooling.length > 0 && (
        <Panel title="Programs this instance needs" description="Nothing is installed by the application. A missing program turns off the feature that needs it and says what to install.">
          <div className="divide-y divide-[var(--divider)]">{d.tooling.map((t) => <ToolRow key={t.name} tool={t} />)}</div>
        </Panel>
      )}
      {dialog === "restart" && (
        <ConfirmDialog title="Restart PostgreSQL" confirmLabel="Restart" onConfirm={() => act("restart")} onClose={() => setDialog(null)}>
          All open connections to this instance are dropped and reconnect after the restart. Queries that are running are cancelled.
        </ConfirmDialog>
      )}
      {dialog === "delete" && (
        <TypedConfirm title="Delete clone" expected={d.id} confirmLabel="Delete clone" onClose={() => setDialog(null)}
          onConfirm={async () => {
            await api(`/api/lakebase/${lb.ref}?confirm=${encodeURIComponent(d.id)}`, { method: "DELETE" });
            toast.success("Clone deleted");
            lb.select("postgres");
            lb.reload();
          }}>
          This stops the clone and deletes its data, backups of it and its Data API and connection settings for good. The instance it was restored from is not touched.
        </TypedConfirm>
      )}
    </div>
  );
}
