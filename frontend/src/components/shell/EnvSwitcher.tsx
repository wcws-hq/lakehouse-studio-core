// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Check, ChevronDown, Layers, Plus, Settings, ShieldAlert } from "lucide-react";
import { CreateEnvDialog } from "@/components/env/CreateEnvDialog";
import { EnvDot } from "@/components/env/EnvDot";
import { STATUS_LABEL } from "@/components/env/envColor";
import { useEnvironment } from "@/components/env/envStore";
import { Badge } from "./Badge";
import { Spinner } from "./Spinner";
import { Menu, type MenuEntry } from "./Menu";
import { toast } from "./toast";
import { useWorkspaceName } from "./useWorkspace";

const TRIGGER = "flex h-8 cursor-pointer items-center gap-2 rounded-lg border border-[var(--line)] px-2.5 text-[13px] font-medium hover:border-[var(--line-strong)] hover:bg-[var(--hover)] max-md:h-10 max-sm:gap-1 max-sm:px-2";

/** Workspace name menu for an API that runs without the launcher: there are no environments to show. */
function WorkspaceMenu() {
  const workspace = useWorkspaceName();
  const items: MenuEntry[] = [
    { type: "label", label: <span className="block pr-4 text-[13px] text-[var(--text)]"><span className="block font-semibold">{workspace}</span><span className="text-[12px] text-[var(--muted)]">Current workspace</span></span> },
    { type: "separator" },
    { label: "Workspace settings", icon: <Settings />, href: "/settings/workspace" },
  ];
  return (
    <Menu align="end" items={items} trigger={
      <button type="button" aria-label="Workspace" data-tour="environment" className={TRIGGER}>
        <span className="max-w-[140px] truncate max-sm:max-w-[40px]">{workspace}</span>
        <ChevronDown size={16} className="text-[var(--muted)]" />
      </button>} />
  );
}

/** Environment menu: current environment with its color, every environment with its status, create and manage entries. */
export function EnvSwitcher() {
  const { managed, items, current, switching, switchTo } = useEnvironment();
  const [creating, setCreating] = useState(false);

  if (!managed || !current) return <WorkspaceMenu />;

  const entries: MenuEntry[] = [
    { type: "label", label: "Environments" },
    ...items.map((e): MenuEntry => ({
      label: <span className="flex items-center gap-2"><span className="truncate">{e.name}</span>{e.protected && <ShieldAlert size={13} className="shrink-0 text-[var(--err)]" aria-label="Protected" />}</span>,
      icon: <EnvDot color={e.color} />,
      description: `${e.slug} · ${e.suspended ? "Suspended" : STATUS_LABEL[e.status]}`,
      trailing: e.slug === current.slug ? <Check size={16} className="ml-2 shrink-0 text-[var(--accent-text)]" aria-label="Current environment" /> : undefined,
      disabled: e.suspended,
      onSelect: e.slug === current.slug ? undefined : () => { switchTo(e.slug).catch((err: unknown) => toast.error(err)); },
    })),
    { type: "separator" },
    { label: "Create environment", icon: <Plus />, onSelect: () => setCreating(true) },
    { label: "Manage environments", icon: <Layers />, href: "/settings/environments" },
    { label: "Workspace settings", icon: <Settings />, href: "/settings/workspace" },
  ];

  return (
    <>
      <Menu align="end" className="w-[280px]" items={entries} disabled={switching !== null} trigger={
        <button type="button" aria-label={`Environment: ${current.name}`} data-tour="environment" className={TRIGGER}>
          {switching ? <Spinner size={14} label="Switching environment" /> : <EnvDot color={current.color} />}
          <span className="max-w-[140px] truncate max-sm:hidden">{switching ? `Switching to ${items.find((e) => e.slug === switching)?.name ?? switching}...` : current.name}</span>
          {current.protected && <><Badge tone="err" className="font-semibold uppercase max-sm:hidden">Protected</Badge><ShieldAlert size={14} className="text-[var(--err)] sm:hidden" aria-hidden /></>}
          <ChevronDown size={16} className="text-[var(--muted)]" />
        </button>} />
      {creating && <CreateEnvDialog onClose={() => setCreating(false)} />}
    </>
  );
}
