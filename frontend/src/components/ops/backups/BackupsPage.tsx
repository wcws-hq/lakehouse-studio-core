// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Clock, DatabaseBackup, HardDrive, ShieldAlert, ShieldCheck, Info } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { Page } from "@/components/admin/SettingsShell";
import { ErrorBanner, fmtBytes, fmtTime, useFetch } from "@/components/admin/ui";
import { Badge, Button, IconTile, Skeleton, Spinner, type Hue } from "@/components/shell";
import BackupDialog from "./BackupDialog";
import BackupsTable from "./BackupsTable";
import ScheduleCard from "./ScheduleCard";
import { ago, type Backup, type CurrentEnv, type Schedule, type Status } from "./types";

function Stat({ label, icon, hue, children, note }: { label: string; icon: ReactNode; hue: Hue; children: ReactNode; note?: ReactNode }) {
  return (
    <div className="flex min-w-0 items-start gap-3 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] px-4 py-3.5">
      <IconTile icon={icon} hue={hue} size="md" />
      <div className="min-w-0">
        <div className="text-[12px] text-[var(--muted)]">{label}</div>
        <div className="mt-0.5 truncate text-[16px] font-semibold leading-6">{children}</div>
        {note && <div className="truncate text-[12px] text-[var(--muted)]" title={typeof note === "string" ? note : undefined}>{note}</div>}
      </div>
    </div>
  );
}

function StatSkeleton() {
  return (
    <div className="flex items-start gap-3 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] px-4 py-3.5" aria-hidden>
      <Skeleton className="size-8 rounded-lg" />
      <div className="grid flex-1 gap-2"><Skeleton className="h-3 w-24" /><Skeleton className="h-4 w-32" /></div>
    </div>
  );
}

function Health({ status }: { status: Status }) {
  if (status.healthy === null) return <Badge>No schedule</Badge>;
  return status.healthy ? <Badge tone="ok" dot>On schedule</Badge> : <Badge tone="err" dot>Overdue</Badge>;
}

export default function BackupsPage() {
  const env = useFetch<CurrentEnv>("/api/environment/current");
  const [creating, setCreating] = useState(false);
  const list = useFetch<{ items: Backup[] }>("/api/backups", 20000);
  const status = useFetch<Status>("/api/backups/status", 20000);
  const schedule = useFetch<Schedule>("/api/backups/schedule");

  // While a backup runs, follow just that backup (cheap) and refresh everything when it ends.
  const runningId = list.data?.items.find((b) => b.status === "running")?.id ?? null;
  const live = useFetch<Backup>(runningId ? `/api/backups/${runningId}` : null, 1500);
  const liveDone = runningId !== null && live.data?.id === runningId && live.data.status !== "running";
  useEffect(() => {
    if (liveDone) { list.reload(); status.reload(); }
  }, [liveDone]); // eslint-disable-line react-hooks/exhaustive-deps

  const reload = () => { list.reload(); status.reload(); schedule.reload(); };
  const canManage = env.data?.permissions?.includes("admin.manage") ?? false;
  const managed = !!env.data?.managed;
  const items = (list.data?.items ?? []).map((b) => (live.data && live.data.id === b.id ? live.data : b));
  const error = list.error ?? status.error ?? schedule.error;
  const s = status.data;
  const running = items.find((b) => b.status === "running");

  return (
    <Page title="Backups" icon={<DatabaseBackup />} iconHue="emerald"
      description="Consistent archives of this environment: the workspace databases, the SQL warehouse and the dbt project, with Delta data and secrets as options. They are stored outside the data directory, so they survive deleting the environment."
      right={<>
        {s && <Health status={s} />}
        {canManage && <Button variant="primary" icon={<DatabaseBackup />} disabled={!!running} onClick={() => setCreating(true)}>Back up now</Button>}
      </>}>
      {error && <ErrorBanner>{error}</ErrorBanner>}
      {!managed && env.data && (
        <div className="mb-4 flex items-start gap-2.5 rounded-lg border border-[var(--accent-line)] bg-[var(--info-bg)] px-3 py-2.5 text-[var(--accent-text)]">
          <Info size={16} className="mt-0.5 shrink-0" aria-hidden />
          <span>This API runs without the environment launcher, so restoring is not available. Backups can still be made, verified and downloaded.</span>
        </div>
      )}
      <div className="mb-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {!s && !status.error && Array.from({ length: 4 }, (_, i) => <StatSkeleton key={i} />)}
        {s && (
          <>
            <Stat label="Last successful backup" icon={<ShieldCheck />} hue="emerald" note={s.last_ok_at ? fmtTime(s.last_ok_at) : undefined}>{ago(s.age_hours)}</Stat>
            <Stat label="Next scheduled backup" icon={<Clock />} hue="blue" note={s.schedule_enabled ? undefined : "No schedule"}>{s.next_run_at ? fmtTime(s.next_run_at) : "-"}</Stat>
            <Stat label="Stored" icon={<HardDrive />} hue="violet" note={`Keeping the newest ${s.retention_count}`}>{s.count} {s.count === 1 ? "backup" : "backups"}, {fmtBytes(s.total_bytes)}</Stat>
            <Stat label="Last failure" icon={<ShieldAlert />} hue={s.last_failed_at ? "rose" : "cyan"} note={s.last_error ?? undefined}>{s.last_failed_at ? fmtTime(s.last_failed_at) : "None"}</Stat>
          </>
        )}
      </div>
      {running && (
        <div role="status" className="mb-4 flex items-center gap-2 rounded-lg border border-[var(--accent-line)] bg-[var(--accent-bg)] px-3 py-2.5">
          <Spinner size={16} />
          <span>Backup in progress: {running.stage ?? "starting"}. This page updates by itself.</span>
        </div>
      )}
      {(list.data || !list.error) && (
        <BackupsTable items={items} loading={!list.data && !list.error} canManage={canManage} canRestore={canManage && managed}
          envSlug={env.data?.slug ?? ""} envName={env.data?.name ?? ""} reload={reload} />
      )}
      <div className="mt-6">
        {schedule.data && <ScheduleCard key={schedule.data.updated_at} schedule={schedule.data} canManage={canManage} onSaved={reload} />}
      </div>
      {creating && <BackupDialog onClose={() => setCreating(false)} onCreated={reload} />}
    </Page>
  );
}
