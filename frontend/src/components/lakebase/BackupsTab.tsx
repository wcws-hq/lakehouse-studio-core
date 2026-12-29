// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState } from "react";
import { Archive, CalendarClock, Clock, DatabaseBackup, HardDrive, History, Play, Settings2, ShieldCheck, Trash2, Activity } from "lucide-react";
import { api } from "@/app/lib";
import { ago } from "@/components/catalog/api";
import { fmtBytes, useFetch } from "@/components/admin/ui";
import { Badge, Button, Select, Skeleton, Spinner, toast } from "@/components/shell";
import ConfirmDialog from "@/components/compute/ConfirmDialog";
import Notice from "@/components/compute/Notice";
import { CopyField, Panel, Rows, StatCard } from "@/components/compute/ui";
import { useInstance } from "./context";
import FetchNotice from "./FetchNotice";
import HistoryPanel from "./backups/HistoryPanel";
import RestoreDialog from "./backups/RestoreDialog";
import RestoreProgress from "./backups/RestoreProgress";
import SettingsDialog from "./backups/SettingsDialog";
import { ResultsPanel, SetsPanel } from "./backups/SetsPanel";
import { lasted, utcText, WEEKDAYS } from "./backups/format";
import type { BackupList, BackupRun, BackupSettings, BackupStatus, BackupType, OperationResult, Page, RestoreJob } from "./backups/types";

const STATUS_POLL_MS = 10000;
const STATUS_POLL_RUNNING_MS = 3000;
const DEFAULT_PAGE_SIZE = 20;
const RESULTS_PAGE_SIZE = 5;
const TYPE_OPTIONS = [
  { value: "full", label: "Full backup", description: "Everything. The base for the others" },
  { value: "diff", label: "Differential", description: "Changes since the last full backup" },
  { value: "incr", label: "Incremental", description: "Changes since the last backup of any kind" },
];

type Dialogs = { kind: "settings" | "restore" | "enable" | "expire" } | { kind: "progress"; job: RestoreJob };

function scheduleText(s: BackupStatus["schedule"]): string {
  if (!s.enabled) return "Not scheduled";
  const parts = [`Full on ${WEEKDAYS[s.full_weekday]}`];
  if (s.diff_daily) parts.push("differential daily");
  if (s.incr_every_hours) parts.push(`incremental every ${s.incr_every_hours} h`);
  return `${parts.join(", ")}, at ${s.time_utc} UTC`;
}

export default function BackupsTab() {
  const lb = useInstance();
  const [dialog, setDialog] = useState<Dialogs | null>(null);
  const [type, setType] = useState<BackupType>("full");
  const [busy, setBusy] = useState<string | null>(null);
  const inflight = useRef(false);
  const [offset, setOffset] = useState(0);
  const [size, setSize] = useState(DEFAULT_PAGE_SIZE);
  const status = useFetch<BackupStatus>(`/api/lakebase/${lb.ref}/backups/status`, STATUS_POLL_MS);
  const s = status.data;
  const configured = !!s?.archiving.configured;
  const settings = useFetch<BackupSettings>(s && s.state !== "tool_missing" ? `/api/lakebase/${lb.ref}/backups/settings` : null);
  const list = useFetch<BackupList>(configured ? `/api/lakebase/${lb.ref}/backups/list` : null);
  const history = useFetch<Page<BackupRun>>(s && s.state !== "tool_missing" ? `/api/lakebase/${lb.ref}/backups/runs?limit=${size}&offset=${offset}` : null, s?.running_backup ? STATUS_POLL_RUNNING_MS : 0);
  const results = useFetch<Page<OperationResult>>(configured && !settings.error ? `/api/lakebase/${lb.ref}/backups/operations?limit=${RESULTS_PAGE_SIZE}` : null);
  const running = s?.running_backup ?? null;
  const canManage = !!settings.data;
  const usable = s?.state === "ok" || s?.state === "failing";

  // A backup that just ended changes the history, the set list and the figures at the top.
  const marker = `${s?.running_backup?.id ?? ""}:${s?.last_ok?.id ?? ""}:${s?.last_failed?.id ?? ""}`;
  const { reload: reloadHistory } = history;
  const { reload: reloadList } = list;
  const { reload: reloadStatus } = status;
  useEffect(() => { reloadHistory(); reloadList(); }, [marker, reloadHistory, reloadList]);
  useEffect(() => { if (running) { const t = setInterval(reloadStatus, STATUS_POLL_RUNNING_MS); return () => clearInterval(t); } }, [running, reloadStatus]);

  const refresh = () => { status.reload(); settings.reload(); list.reload(); history.reload(); results.reload(); lb.reload(); };
  const act = async (key: string, work: () => Promise<void>) => {
    if (inflight.current) return;
    inflight.current = true;
    setBusy(key);
    try { await work(); } catch (e) { toast.error(e); } finally { inflight.current = false; setBusy(null); }
  };
  const runBackup = () => act("run", async () => {
    await api(`/api/lakebase/${lb.ref}/backups/run`, { method: "POST", body: JSON.stringify({ type, request_key: crypto.randomUUID() }) });
    toast.success("Backup started");
    refresh();
  });
  const operation = (kind: "check" | "verify", call: () => Promise<OperationResult>) => act(kind, async () => {
    const out = await call();
    toast.success(out.status === "ok" ? `${kind === "check" ? "Check" : "Verify"} passed` : `${kind} reported a problem`);
    refresh();
  });

  if (!s) return status.error ? <FetchNotice error={status.error} stale={false} what="the backup status" onRetry={status.reload} /> : <div role="status" aria-label="Loading" className="flex flex-col gap-3"><Skeleton className="h-20 w-full" /><Skeleton className="h-64 w-full" /></div>;
  const a = s.archiving;
  const archivingValue = a.failing ? "Failing" : a.active ? "Active" : a.configured ? "Waiting" : "Off";
  return (
    <div className="flex flex-col gap-4">
      <FetchNotice error={status.error} stale what="the backup status" onRetry={status.reload} />
      {s.state === "tool_missing" && (
        <Notice tone="warn">
          <div className="flex flex-col gap-3">
            <div>{s.message}</div>
            <CopyField label="Ubuntu" noun="Ubuntu command" value={s.tool.install.ubuntu} />
            <CopyField label="macOS" noun="macOS command" value={s.tool.install.macos} />
          </div>
        </Notice>
      )}
      {s.state === "stopped" && <Notice tone="warn">{lb.instance?.label} is not running. Backups and restores from this tab need it running; start it on the Overview tab.</Notice>}
      {a.failing && <Notice>WAL archiving has been failing{a.failing_for_seconds ? ` for ${lasted(a.failing_for_seconds)}` : ""}. The server cannot copy its WAL to the repository, so a restore cannot reach times after {utcText(a.last_archived_at)} and WAL piles up on disk. Check the repository and run Check.</Notice>}
      {a.restart_required && <Notice tone="warn">A repository secret changed. The server uses it for archiving only after its next restart.</Notice>}
      {s.repo.verification && s.state !== "tool_missing" && <Notice tone="info">{s.repo.verification}</Notice>}
      {s.restore && <Notice tone="info"><div className="flex items-center gap-3"><Spinner size={14} className="text-current" /><span className="flex-1">A restore is running.</span><Button size="sm" onClick={() => setDialog({ kind: "progress", job: s.restore as RestoreJob })}>View progress</Button></div></Notice>}
      {s.state === "not_enabled" && (
        <Panel title="Set up backups" description="Two steps, then backups and point-in-time restore are available.">
          <div className="flex flex-col gap-3">
            <ol className="list-decimal pl-5 leading-6">
              <li>Choose where backups are kept, whether they are encrypted, how long they are kept and when they run. A local folder works without further setup.</li>
              <li>Turn on WAL archiving. The server restarts once for this: connections are dropped and it is unavailable for a few seconds.</li>
            </ol>
            <div className="flex flex-wrap gap-2">
              <Button icon={<Settings2 />} disabled={!canManage} onClick={() => setDialog({ kind: "settings" })}>Backup settings</Button>
              <Button variant="primary" icon={<ShieldCheck />} disabled={!canManage || !s.running} onClick={() => setDialog({ kind: "enable" })}>Turn on archiving</Button>
            </div>
            {!s.running && <Notice tone="info">Start the instance first: archiving is switched on through the running server.</Notice>}
          </div>
        </Panel>
      )}

      <div className="grid grid-cols-[repeat(auto-fit,minmax(210px,1fr))] gap-3">
        <StatCard icon={<Archive />} hue={a.failing ? "rose" : a.active ? "emerald" : "amber"} label="WAL archiving" value={archivingValue} hint={a.last_archived_at ? `Last segment ${ago(a.last_archived_at)}` : "Nothing archived yet"} />
        <StatCard icon={<Clock />} hue="cyan" label="Last good backup" value={s.last_ok ? ago(s.last_ok.finished_at) : "None"} hint={s.last_ok?.label ?? "No backup has finished"} />
        <StatCard icon={<Activity />} hue="violet" label="WAL waiting" value={a.wal_lag_bytes == null ? "None" : fmtBytes(a.wal_lag_bytes)} hint="Not yet in the repository" />
        <StatCard icon={<HardDrive />} hue="emerald" label="Repository size" value={s.repo.bytes == null ? "None" : fmtBytes(s.repo.bytes)} hint={`${s.repo.type === "posix" ? "Local disk" : s.repo.type.toUpperCase()}${s.repo.encrypted ? ", encrypted" : ""}`} />
        <StatCard icon={<CalendarClock />} hue="amber" label="Next scheduled" value={s.schedule.enabled && s.schedule.next_run_at ? utcText(s.schedule.next_run_at) : "Not scheduled"} hint={s.schedule.enabled ? scheduleText(s.schedule) : "Set one in Backup settings"} />
      </div>

      <Panel title="Backups" description={running ? `A ${running.type} backup is running` : undefined}
        actions={<div className="flex flex-wrap items-center gap-2">
          <Select aria-label="Backup type" value={type} onChange={(v) => setType(v as BackupType)} options={TYPE_OPTIONS} className="min-w-[170px]" disabled={!usable || !canManage} />
          <Button variant="primary" icon={<Play />} loading={busy === "run" || !!running} disabled={!usable || !canManage || !!running} onClick={runBackup}>{running ? "Running" : "Run backup"}</Button>
          <Button icon={<DatabaseBackup />} disabled={!usable || !canManage} onClick={() => setDialog({ kind: "restore" })}>Restore to a point in time</Button>
        </div>}>
        <div className="flex flex-wrap items-center gap-2">
          <Button icon={<ShieldCheck />} loading={busy === "check"} disabled={!usable || !canManage || !!busy}
            onClick={() => operation("check", () => api<OperationResult>(`/api/lakebase/${lb.ref}/backups/check`, { method: "POST" }))}>Check</Button>
          <Button icon={<History />} loading={busy === "verify"} disabled={!usable || !canManage || !!busy}
            onClick={() => operation("verify", () => api<OperationResult>(`/api/lakebase/${lb.ref}/backups/verify`, { method: "POST" }))}>Verify</Button>
          <Button icon={<Trash2 />} disabled={!usable || !canManage || !!busy} onClick={() => setDialog({ kind: "expire" })}>Remove expired</Button>
          <Button icon={<Settings2 />} disabled={!canManage} onClick={() => setDialog({ kind: "settings" })}>Backup settings</Button>
          {s.last_failed && !s.last_ok?.id && <Badge tone="err" dot>Last backup failed</Badge>}
        </div>
        {settings.data && (
          <div className="mt-4">
            <Rows rows={[
              ["Repository", <span key="r" className="mono text-[12px]">{settings.data.repo.location}</span>],
              ["Keeps", `${settings.data.retention.full} full, ${settings.data.retention.diff} differential, WAL for ${settings.data.retention.archive} full`],
              ["Schedule", scheduleText(settings.data.schedule)],
              ["Archive timeout", `${settings.data.archive_timeout_seconds} seconds`],
            ]} />
          </div>
        )}
        <FetchNotice className="mt-4" error={settings.error} stale={false} what="the repository details and actions" onRetry={settings.reload} />
      </Panel>

      {configured && <SetsPanel list={list.data} error={list.error} onRetry={list.reload} />}
      <HistoryPanel page={history.data} error={history.error} onRetry={history.reload} offset={offset} size={size} onOffset={setOffset} onSize={setSize} />
      {configured && canManage && <ResultsPanel page={results.data} error={results.error} onRetry={results.reload} />}

      {dialog?.kind === "settings" && settings.data && <SettingsDialog settings={settings.data} onDone={refresh} onClose={() => setDialog(null)} />}
      {dialog?.kind === "restore" && <RestoreDialog onStarted={(job) => { refresh(); setDialog({ kind: "progress", job }); }} onClose={() => setDialog(null)} />}
      {dialog?.kind === "progress" && <RestoreProgress job={dialog.job} onFinished={refresh} onClose={() => setDialog(null)} />}
      {dialog?.kind === "enable" && (
        <ConfirmDialog title="Turn on WAL archiving" confirmLabel="Restart and turn on" onClose={() => setDialog(null)}
          onConfirm={async () => {
            await api(`/api/lakebase/${lb.ref}/backups/archiving`, { method: "POST", body: JSON.stringify({ restart: true }) });
            toast.success("WAL archiving is on");
            refresh();
          }}>
          {lb.instance?.label} restarts now. Every open connection is dropped and programs using the database reconnect or need a retry. Then the repository is created and checked. Run the first backup after that.
        </ConfirmDialog>
      )}
      {dialog?.kind === "expire" && (
        <ConfirmDialog title="Remove expired backups" confirmLabel="Remove expired" danger onClose={() => setDialog(null)}
          onConfirm={async () => {
            await api(`/api/lakebase/${lb.ref}/backups/expire`, { method: "POST", body: JSON.stringify({}) });
            toast.success("Expired backups removed");
            refresh();
          }}>
          Applies your retention policy now: backups beyond {s.retention.full} full and {s.retention.diff} differential, and the WAL only they needed, are deleted from the repository. This is done automatically after each backup too.
        </ConfirmDialog>
      )}
    </div>
  );
}
