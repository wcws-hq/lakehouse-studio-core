// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useRef, useState } from "react";
import { Ellipsis, Layers, Lock, Play, Plus, RotateCw, Settings, ShieldAlert, Snowflake, Square, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { useAuth, useHasPermission } from "@/components/auth/session";
import { Page } from "@/components/admin/SettingsShell";
import { ErrorBanner } from "@/components/admin/ui";
import { Badge, Button, EmptyState, IconButton, Menu, Table, toast, type Column, type MenuEntry } from "@/components/shell";
import { CreateEnvDialog } from "@/components/env/CreateEnvDialog";
import { EnvDot } from "@/components/env/EnvDot";
import { ENV_COLORS, STATUS_LABEL, STATUS_TONE } from "@/components/env/envColor";
import { useEnvironment } from "@/components/env/envStore";
import { TypedConfirmDialog } from "@/components/env/TypedConfirmDialog";
import { LearnMore } from "@/components/help/LearnMore";
import type { Env } from "@/components/env/types";
import { DeleteEnvDialog } from "./DeleteEnvDialog";
import { EnvGate } from "./EnvGate";
import { EnvTabs } from "./EnvTabs";

type Action = "start" | "stop" | "restart";
const VERB: Record<Action, string> = { start: "Start", stop: "Stop", restart: "Restart" };
const EFFECT: Record<Action, string> = { start: "Starting", stop: "Stopping", restart: "Restarting" };
const DONE: Record<Action, string> = { start: "started", stop: "stopped", restart: "restarted" };

function RowActions({ env, current, busy, onAction, onDelete }: { env: Env; current: boolean; busy: boolean; onAction: (a: Action) => void; onDelete: () => void }) {
  const up = env.status === "running" || env.status === "starting";
  const user = useAuth().status.user;
  const canEdit = useHasPermission("admin.manage"); // starting, stopping and restarting need the admin role in that environment (403 otherwise); the list does not say per environment, so the role held here decides
  const canDelete = !user || user.is_account_admin; // deleting an environment needs the account admin role
  const why = "Changing this environment needs the admin role in it.";
  const lock = current ? "You are using this environment" : env.is_default ? "Make another one the default first" : undefined;
  const items: MenuEntry[] = [
    ...(canEdit ? [{ label: "Restart", icon: <RotateCw />, disabled: !up, description: up ? undefined : "Start the environment first", onSelect: () => onAction("restart") }] : []),
    { label: "Open settings", icon: <Settings />, href: `/settings/environments/${env.slug}` },
    ...(canDelete ? [{ type: "separator" as const }, { label: "Delete", icon: <Trash2 />, danger: true, disabled: !!lock, description: lock, onSelect: onDelete }] : []),
  ];
  return (
    <div className="flex items-center justify-end gap-1.5">
      {up ? <Button size="sm" icon={<Square />} disabled={busy || !canEdit} title={canEdit ? undefined : why} onClick={() => onAction("stop")}>Stop</Button>
        : <Button size="sm" icon={<Play />} disabled={busy || env.suspended || !canEdit} title={!canEdit ? why : env.suspended ? "Suspended by an account admin. Resume it in the account console." : undefined} onClick={() => onAction("start")}>Start</Button>}
      <Menu align="end" className="w-[260px]" items={items} disabled={busy} trigger={<IconButton label={`More actions for ${env.name}`} icon={<Ellipsis />} size="sm" />} />
    </div>
  );
}

export default function EnvListPage() {
  const { items, currentSlug, error, loading, refresh } = useEnvironment();
  const user = useAuth().status.user;
  const canCreate = !user || user.is_account_admin; // creating an environment needs the account admin role (403 otherwise)
  const [creating, setCreating] = useState(false);
  const [deleting, setDeleting] = useState<Env | null>(null);
  const [confirming, setConfirming] = useState<{ env: Env; action: Action } | null>(null);
  const [busySlug, setBusySlug] = useState<string | null>(null);
  const acting = useRef(false);

  async function run(env: Env, action: Action) {
    if (acting.current) return;
    acting.current = true;
    setBusySlug(env.slug);
    try {
      await api(`/api/environments/${env.slug}/${action}`, { method: "POST" });
      await refresh();
      toast.success(`Environment ${env.name} ${DONE[action]}`);
    } catch (e) {
      toast.error(e);
    } finally {
      acting.current = false;
      setBusySlug(null);
    }
  }

  function request(env: Env, action: Action) {
    if (env.protected && action !== "start") setConfirming({ env, action });
    else void run(env, action);
  }

  const columns: Column<Env>[] = [
    {
      key: "name", header: "Environment", width: "36%",
      cell: (e) => (
        <div className="flex min-w-0 items-center gap-2.5">
          <span title={ENV_COLORS.find((c) => c.id === e.color)?.label}><EnvDot color={e.color} /></span>
          <div className="min-w-0 leading-4">
            <Link href={`/settings/environments/${e.slug}`} title={e.name} className="block truncate font-medium text-[var(--accent-text)] hover:underline">{e.name}</Link>
            <div className="flex items-center gap-1.5 text-[12px] text-[var(--muted)]">
              <span className="mono truncate">{e.port_offset === undefined ? e.slug : `${e.slug} · port +${e.port_offset}`}</span>
              {e.slug === currentSlug && <Badge tone="info">Current</Badge>}
              {e.is_default && <Badge>Default</Badge>}
            </div>
          </div>
        </div>
      ),
    },
    {
      key: "status", header: "Status", width: "22%",
      cell: (e) => (
        <div className="leading-4">
          <Badge tone={STATUS_TONE[e.status]} dot>{STATUS_LABEL[e.status]}</Badge>
          <div className="mt-0.5 truncate text-[12px] text-[var(--muted)]">{e.run_schedulers ? "Always on" : "On demand"}</div>
          {e.status === "error" && e.last_error && <div className="truncate text-[12px] text-[var(--err)]" title={e.last_error}>{e.last_error}</div>}
        </div>
      ),
    },
    {
      key: "protection", header: "Protection", className: "whitespace-normal py-1.5",
      cell: (e) => (e.protected || e.read_only || e.deploy_freeze ? (
        <span className="flex flex-wrap gap-1">
          {e.protected && <Badge tone="err" icon={<ShieldAlert />}>Protected</Badge>}
          {e.read_only && <Badge tone="warn" icon={<Lock />}>Read-only</Badge>}
          {e.deploy_freeze && <Badge tone="info" icon={<Snowflake />}>Frozen</Badge>}
        </span>
      ) : <span className="text-[var(--muted)]">None</span>),
    },
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "140px", align: "right", cell: (e) => <RowActions env={e} current={e.slug === currentSlug} busy={busySlug === e.slug} onAction={(a) => request(e, a)} onDelete={() => setDeleting(e)} /> },
  ];

  return (
    <EnvGate title="Environments">
      <Page title="Environments" icon={<Layers />} iconHue="amber"
        description={<>Each environment is a separate copy of the workspace data and settings, such as dev and prod. <LearnMore doc="environments" anchor="protection-settings" /></>}
        right={<Button variant="primary" icon={<Plus />} disabled={!canCreate} title={canCreate ? undefined : "Only account admins can create environments."} onClick={() => setCreating(true)}>Create environment</Button>}>
        <EnvTabs active="environments" />
        {error && <ErrorBanner>{error}</ErrorBanner>}
        <Table columns={columns} rows={items} rowKey={(e) => e.slug} loading={loading}
          empty={<EmptyState art="folder" title="No environments yet" description="Create an environment to run a separate copy of the workspace, for example staging or a team sandbox."
            action={<Button variant="primary" icon={<Plus />} onClick={() => setCreating(true)}>Create environment</Button>} />} />
      </Page>
      {creating && <CreateEnvDialog onClose={() => setCreating(false)} />}
      {deleting && <DeleteEnvDialog env={deleting} onClose={() => setDeleting(null)} onDeleted={() => { void refresh(); }} />}
      {confirming && (
        <TypedConfirmDialog title={`${VERB[confirming.action]} ${confirming.env.name}`} expected={confirming.env.name} label="environment name" confirmLabel={VERB[confirming.action]} danger
          body={<><strong>{confirming.env.name}</strong> is a protected environment. {EFFECT[confirming.action]} it interrupts everyone using it.</>}
          onConfirm={() => run(confirming.env, confirming.action)} onClose={() => setConfirming(null)} />
      )}
    </EnvGate>
  );
}
