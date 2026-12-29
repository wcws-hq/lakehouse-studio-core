// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { FolderLock, Info, Lock, LockOpen } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { api, ApiError } from "@/app/lib";
import { Badge, EmptyState, Skeleton, toast } from "@/components/shell";
import { IDENTITY_TRAIL } from "@/components/admin/PrincipalsPage";
import { Page } from "@/components/admin/SettingsShell";
import { Btn, ConfirmDialog, ErrorBanner, cx } from "@/components/admin/ui";
import type { WorkspaceVisibility, WorkspaceVisibilityMode, WorkspaceVisibilityPreview } from "./types";
import { rbacApi, useAsync } from "./useRbac";

const MODES: { id: WorkspaceVisibilityMode; title: string; icon: ReactNode; description: string }[] = [
  { id: "private", title: "Private", icon: <Lock size={16} aria-hidden />,
    description: "Only the creator, workspace admins and the people it is shared with can see folders, notebooks, saved queries, dashboards and the ML and AI objects (experiments, models, endpoints, agents, apps and the rest). Each person starts in their own home folder, and the Shared folder is open to everyone." },
  { id: "open", title: "Open", icon: <LockOpen size={16} aria-hidden />,
    description: "Like Databricks: everyone with the permission can see items that nobody restricted, except what is in a personal folder (Users/your name). ML and AI objects become readable to everyone, never changeable." },
];

const plural = (n: number, one: string, many = `${one}s`) => `${n.toLocaleString()} ${n === 1 ? one : many}`;

function ModeCard({ title, icon, description, current, selected, disabled, onPick }: {
  title: string; icon: ReactNode; description: string; current: boolean; selected: boolean; disabled: boolean; onPick: () => void;
}) {
  return (
    <button type="button" role="radio" aria-checked={selected} disabled={disabled} onClick={onPick}
      className={cx("flex min-w-0 flex-1 cursor-pointer flex-col items-start gap-1.5 rounded-lg border p-4 text-left transition-colors disabled:cursor-default",
        selected ? "border-[var(--accent)] bg-[var(--info-bg)]" : "border-[var(--line)] bg-[var(--panel)] hover:border-[var(--line-strong)] enabled:hover:bg-[var(--surface-3)]")}>
      <span className="flex flex-wrap items-center gap-2 text-[14px] font-semibold">
        {icon}{title}
        {current && <Badge tone="ok" dot>Current</Badge>}
      </span>
      <span className="text-[13px] leading-5 text-[var(--muted)]">{description}</span>
    </button>
  );
}

function Stat({ label, value }: { label: string; value: number }) {
  return (
    <div className="min-w-0 rounded-lg border border-[var(--divider)] px-3 py-2">
      <div className="text-[18px] font-semibold leading-7">{value.toLocaleString()}</div>
      <div className="text-[12px] text-[var(--muted)]">{label}</div>
    </div>
  );
}

function ImpactPreview({ preview }: { preview: WorkspaceVisibilityPreview }) {
  return (
    <section aria-label="Impact preview" className="space-y-4 rounded-lg border border-[var(--line)] bg-[var(--panel)] p-4">
      <h2 className="text-[14px] font-semibold">Impact preview</h2>
      <p className="text-[14px] font-semibold leading-6">{preview.summary}</p>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label="Folders" value={preview.folders} />
        <Stat label="Notebooks" value={preview.notebooks} />
        <Stat label="Saved queries" value={preview.queries} />
        <Stat label="Dashboards" value={preview.dashboards} />
      </div>
      <p className="text-[13px] leading-5 text-[var(--muted)]">
        {plural(preview.without_creator, "item")} {preview.without_creator === 1 ? "has" : "have"} no recorded creator. In private mode only workspace admins can see those until someone shares them.
      </p>
      <p className="flex items-start gap-2 text-[13px] text-[var(--muted)]"><Info size={14} aria-hidden className="mt-0.5 shrink-0" />This is a dry run. Nothing is changed until you press Apply.</p>
    </section>
  );
}

function useVisibility() {
  const [state, setState] = useState<{ data: WorkspaceVisibility | null; denied: boolean; error: string | null }>({ data: null, denied: false, error: null });
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let alive = true;
    api<WorkspaceVisibility>("/api/rbac/workspace-visibility", { quiet: true })
      .then((data) => { if (alive) setState({ data, denied: false, error: null }); })
      .catch((e: Error) => { if (alive) setState({ data: null, denied: e instanceof ApiError && e.status === 403, error: e.message }); });
    return () => { alive = false; };
  }, [tick]);
  return { ...state, reload: () => { setState((s) => ({ ...s, error: null })); setTick((t) => t + 1); } };
}

export default function WorkspaceItemsPage() {
  const vis = useVisibility();
  const [chosen, setChosen] = useState<WorkspaceVisibilityMode | null>(null);
  const [version, setVersion] = useState(0);
  const [confirming, setConfirming] = useState(false);

  const current = vis.data?.mode;
  const target = chosen && chosen !== current ? chosen : null;
  const preview = useAsync(target ? `${target}|${version}` : null, () => rbacApi.previewWorkspaceVisibility(target!));

  const page = (body: ReactNode) => (
    <Page trail={IDENTITY_TRAIL} title="Workspace items" icon={<FolderLock />} iconHue="amber" narrow
      description="Decide who can see folders, notebooks, saved queries and dashboards: only the people they belong to, or everyone with the permission.">
      {body}
    </Page>
  );

  if (vis.denied) {
    return page(<EmptyState art="folder" title="You do not have access to this setting"
      description="Workspace item visibility is managed by workspace admins. Ask a workspace admin if you need to see or change it." />);
  }
  if (vis.error) return page(<ErrorBanner onRetry={vis.reload}>{vis.error}</ErrorBanner>);
  if (!vis.data || !current) return page(<div role="status" aria-label="Loading" className="space-y-3"><Skeleton className="h-24 w-full" /><Skeleton className="h-40 w-full" /></div>);

  async function apply() {
    const done = await rbacApi.setWorkspaceVisibility(target!);
    toast.success(`Workspace items are now ${done.mode}`);
    setChosen(null);
    setVersion((v) => v + 1);
    vis.reload();
  }

  return page(
    <div className="space-y-6">
      <div>
        <div role="radiogroup" aria-label="Workspace item visibility" className="flex flex-col gap-3 md:flex-row">
          {MODES.map((m) => (
            <ModeCard key={m.id} title={m.title} icon={m.icon} description={vis.data!.modes[m.id] ?? m.description} current={current === m.id} selected={(chosen ?? current) === m.id}
              disabled={false} onPick={() => { setChosen(m.id === current ? null : m.id); }} />
          ))}
        </div>
        <p className="mt-2 text-[13px] text-[var(--muted)]">
          Workspace admins can always see every item. To revert, come back to this page, pick the other mode and press Apply. Sharing you set up on items is kept in both modes.
        </p>
      </div>

      {target && preview.error && <ErrorBanner onRetry={preview.reload}>{preview.error}</ErrorBanner>}
      {target && preview.loading && <div role="status" aria-label="Loading the impact preview"><Skeleton className="h-48 w-full" /></div>}
      {target && preview.data && <ImpactPreview preview={preview.data} />}

      {target && (
        <div className="flex flex-wrap items-center gap-2">
          <Btn variant="primary" disabled={!preview.data} onClick={() => setConfirming(true)}>Apply</Btn>
          <Btn onClick={() => setChosen(null)}>Cancel</Btn>
        </div>
      )}

      {confirming && preview.data && target && (
        <ConfirmDialog title={`Switch workspace items to ${target}`} confirmLabel="Apply" onClose={() => setConfirming(false)} onConfirm={apply}
          body={(
            <div className="space-y-2">
              <p className="font-semibold">{preview.data.summary}</p>
              <p className="text-[var(--muted)]">You can switch back at any time from this page.</p>
            </div>
          )} />
      )}
    </div>,
  );
}
