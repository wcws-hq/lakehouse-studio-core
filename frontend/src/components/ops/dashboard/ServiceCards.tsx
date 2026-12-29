// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { CalendarClock, Layers, Server } from "lucide-react";
import { Badge, StatusDot } from "@/components/shell";
import type { Environment, Environments, Scheduler, Sidecar } from "./types";
import { Card, CardLink, Muted, SERVICE_TONE, StateLabel, fmtWhen } from "./ui";

/** Every workspace instance the control plane runs. Only shown on a managed install (several workspaces behind one proxy). */
export function InstancesCard({ envs }: { envs: Environments | null }) {
  if (!envs?.managed) return null;
  const tile = (e: Environment) => (
    <li key={e.slug} className="flex min-w-0 items-start gap-3 rounded-lg border border-[var(--divider)] bg-[var(--surface-2)] px-3 py-2.5">
      <StatusDot tone={SERVICE_TONE[e.status] ?? "neutral"} className="mt-1.5" title={e.status} />
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <span className="truncate font-medium" title={e.name}>{e.name}</span>
          {e.slug === envs.current && <Badge tone="info">This workspace</Badge>}
          {e.suspended && <Badge tone="warn">Suspended</Badge>}
        </div>
        <div className="mt-0.5 truncate text-[12px] text-[var(--muted)]">
          <span className="capitalize">{e.status}</span>
          {e.status === "running" && e.started_at ? `, started ${fmtWhen(e.started_at)}` : ""}
        </div>
        {e.last_error && <div className="mt-0.5 break-words text-[12px] text-[var(--err)]">{e.last_error}</div>}
      </div>
    </li>
  );
  return (
    <Card title="Instances" note="Each workspace runs as its own server process." icon={<Layers />} hue="emerald" action={<CardLink href="/settings/environments">Manage</CardLink>}>
      <ul className="grid gap-2 sm:grid-cols-2 xl:grid-cols-3">{envs.items.map(tile)}</ul>
    </Card>
  );
}

export function ServicesCard({ sidecars, loading }: { sidecars: Sidecar[] | null; loading: boolean }) {
  return (
    <Card title="Managed services" note="Helper servers started on demand." icon={<Server />} hue="cyan" loading={loading}>
      <ul className="divide-y divide-[var(--divider)]">
        {sidecars?.map((s) => (
          <li key={s.id} className="flex items-center gap-3 py-2">
            <span className="w-[150px] shrink-0 truncate font-medium" title={s.label}>{s.label}</span>
            <span className="w-[96px] shrink-0"><StateLabel state={s.state} /></span>
            <span className="min-w-0 flex-1 truncate text-[12px] text-[var(--muted)]" title={s.detail ?? undefined}>{s.detail}</span>
            {s.port !== null && <span className="shrink-0 rounded bg-[var(--tag-bg)] px-1.5 text-[12px] tabular-nums text-[var(--muted)]">:{s.port}</span>}
          </li>
        ))}
      </ul>
    </Card>
  );
}

export function SchedulersCard({ schedulers, loading }: { schedulers: Scheduler[] | null; loading: boolean }) {
  const dead = schedulers?.filter((s) => !s.alive && s.required).length ?? 0;
  return (
    <Card title="Schedulers" icon={<CalendarClock />} hue={dead > 0 ? "rose" : "violet"} note={dead > 0 ? `${dead} required ${dead === 1 ? "thread is" : "threads are"} not running.` : "Background threads. Idle means the feature is not in use."} loading={loading}>
      {schedulers?.length === 0 && <Muted>No schedulers reported.</Muted>}
      <ul className="grid gap-x-6 sm:grid-cols-2">
        {schedulers?.map((s) => (
          <li key={s.id} className="flex items-center justify-between gap-3 border-b border-[var(--divider)] py-2">
            <span className="min-w-0 truncate" title={s.label}>{s.label}</span>
            {s.alive ? <Badge tone="ok" dot>Alive</Badge> : s.required ? <Badge tone="err" dot>Dead</Badge> : <Badge tone="neutral">Idle</Badge>}
          </li>
        ))}
      </ul>
    </Card>
  );
}
