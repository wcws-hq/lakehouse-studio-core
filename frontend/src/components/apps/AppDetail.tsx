// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { AlertTriangle, ExternalLink, MoreVertical, Play, RefreshCw, Rocket, Square, Star, Trash2 } from "lucide-react";
import { api, API } from "@/app/lib";
import { Breadcrumb, Button, Dialog, EmptyState, IconButton, Menu, Page, PageHeader, Skeleton, Tabs, toast } from "@/components/shell";
import { ErrorBanner } from "@/components/workspace/ui";
import { EnvTab } from "./EnvTab";
import { BUILD_APPS_REASON, useCanBuildApps, usePolled } from "./hooks";
import { LogsTab } from "./LogsTab";
import { OverviewTab } from "./OverviewTab";
import { BuildNotice, ComputeStatus, Framework, FrameworkTile, SandboxChip } from "./parts";
import { ResourcesTab } from "./ResourcesTab";
import { SettingsTab } from "./SettingsTab";
import { SourceTab } from "./SourceTab";
import { isActive, type AppInfo, type Deployment } from "./types";

const USE_TABS = ["overview", "settings"]; // CAN USE opens the app; source, logs, variables and resources need CAN MANAGE
const TABS = [
  { value: "overview", label: "Overview" },
  { value: "logs", label: "Logs" },
  { value: "source", label: "Source" },
  { value: "env", label: "Environment" },
  { value: "resources", label: "Resources" },
  { value: "settings", label: "Settings" },
] as const;
type TabId = (typeof TABS)[number]["value"];
const ACTION_PROGRESS = { start: "Starting", stop: "Stopping", restart: "Restarting" };

export default function AppDetail() {
  const id = useParams<{ id: string }>().id;
  const router = useRouter();
  const search = useSearchParams();
  const requested = search.get("tab");
  const app = usePolled<AppInfo>(`/api/apps/${id}`, 2000);
  const a = app.data;
  const canBuild = useCanBuildApps();
  const tabs = a && !a.can_manage ? TABS.filter((t) => USE_TABS.includes(t.value)) : TABS;
  const tab: TabId = tabs.some((t) => t.value === requested) ? (requested as TabId) : "overview";
  const deployments = usePolled<{ items: Deployment[] }>(`/api/apps/${id}/deployments`, 4000);
  const [busy, setBusy] = useState(false);
  const acting = useRef(false); // state is stale within one event tick, so a double click needs its own guard
  const [deploying, setDeploying] = useState(false);
  const [confirmDeploy, setConfirmDeploy] = useState(search.get("deploy") === "1");
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [deleting, setDeleting] = useState(false);

  const reload = app.reload;
  const act = useCallback(async (action: "start" | "stop" | "restart") => {
    if (acting.current) return;
    acting.current = true;
    setBusy(true);
    try {
      await api(`/api/apps/${id}/${action}`, { method: "POST" });
      toast.success(`${ACTION_PROGRESS[action]} app`);
      reload();
    } catch (e) {
      toast.error(e);
    } finally {
      acting.current = false;
      setBusy(false);
    }
  }, [id, reload]);

  // The list opens this page with ?deploy=1; drop the flag so a reload does not ask again.
  useEffect(() => {
    if (search.get("deploy") === "1") router.replace(`/apps/${id}${requested ? `?tab=${requested}` : ""}`, { scroll: false });
  }, [search, router, id, requested]);

  async function deploy() {
    setConfirmDeploy(false);
    setDeploying(true);
    const progress = toast.loading("Deploying app");
    try {
      await api(`/api/apps/${id}/deploy`, { method: "POST" });
      toast.success("App deployed", { id: progress });
    } catch (e) {
      toast.dismiss(progress);
      toast.error(e);
    } finally {
      setDeploying(false);
      reload();
      deployments.reload();
    }
  }

  async function remove() {
    if (deleting) return;
    setDeleting(true);
    try {
      await api(`/api/apps/${id}`, { method: "DELETE" });
      toast.success("App deleted");
      router.push("/apps");
    } catch (e) {
      toast.error(e);
      setConfirmDelete(false);
      setDeleting(false);
    }
  }

  async function toggleStar() {
    if (!app.data) return;
    try {
      await api(`/api/apps/${id}`, { method: "PATCH", body: JSON.stringify({ starred: !app.data.starred }) });
      toast.success(app.data.starred ? "Removed from favorites" : "Added to favorites");
      reload();
    } catch (e) {
      toast.error(e);
    }
  }

  if (!a) {
    return (
      <Page>
        <Breadcrumb items={[{ label: "Apps", href: "/apps" }, { label: "App" }]} className="mb-2" />
        {app.error ? (
          <EmptyState art="search" title="This app could not be loaded" description={app.error} action={<Button variant="primary" href="/apps">Back to apps</Button>} />
        ) : (
          <div role="status" aria-label="Loading app" className="space-y-3"><div className="flex items-center gap-3"><Skeleton className="size-10 rounded-[10px]" /><Skeleton className="h-6 w-56" /></div><Skeleton className="h-[420px] w-full rounded-xl" /></div>
        )}
      </Page>
    );
  }
  const active = isActive(a);

  return (
    <Page>
      <PageHeader breadcrumb={[{ label: "Apps", href: "/apps" }, { label: a.name }]}
        icon={<FrameworkTile kind={a.kind} size="lg" />} title={a.name}
        description={(
          <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <ComputeStatus status={a.status} />
            <Framework kind={a.kind} />
            <SandboxChip sandboxed={a.sandboxed} />
            {a.description && <span className="min-w-0 max-w-[560px] truncate" title={a.description}>{a.description}</span>}
          </span>
        )}
        actions={(
          <>
            <IconButton label={a.starred ? "Remove from favorites" : "Add to favorites"} icon={<Star className={a.starred ? "fill-[var(--warn)] text-[var(--warn)]" : undefined} />} onClick={toggleStar} />
            {a.status === "running"
              ? <Button href={`${API}${a.proxy_path}`} target="_blank" rel="noreferrer" icon={<ExternalLink />}>Open app</Button>
              : <Button icon={<ExternalLink />} disabled title="Start the app to open it">Open app</Button>}
            {a.can_manage && (
              <>
                {active
                  ? <Button icon={<Square />} onClick={() => act("stop")} disabled={busy}>Stop</Button>
                  : <Button icon={<Play />} onClick={() => act("start")} disabled={busy || !canBuild} title={canBuild ? undefined : BUILD_APPS_REASON}>Start</Button>}
                <Button variant="primary" icon={<Rocket />} onClick={() => setConfirmDeploy(true)} loading={deploying} disabled={!canBuild} title={canBuild ? undefined : BUILD_APPS_REASON}>Deploy</Button>
                <Menu align="end" trigger={<IconButton label="More actions" icon={<MoreVertical />} />}
                  items={[
                    { label: "Restart", icon: <RefreshCw />, onSelect: () => act("restart"), disabled: busy || !canBuild, description: canBuild ? undefined : "Needs apps.create" },
                    { type: "separator" },
                    { label: "Delete", icon: <Trash2 />, danger: true, onSelect: () => setConfirmDelete(true) },
                  ]} />
              </>
            )}
          </>
        )}
        tabs={<Tabs value={tab} tabs={tabs.map((t) => ({ value: t.value, label: t.label, href: `/apps/${id}?tab=${t.value}` }))} />} />

      {a.can_manage && !canBuild && <BuildNotice className="mb-4" />}

      {a.can_manage && a.status === "crashed" && (
        <div role="alert" className="mb-4 flex items-center gap-3 rounded-lg border border-[var(--accent-6-line)] bg-[var(--err-bg)] px-4 py-3">
          <AlertTriangle size={18} className="shrink-0 text-[var(--err)]" />
          <span className="min-w-0 flex-1">The app exited{a.exit_code != null ? ` with code ${a.exit_code}` : " unexpectedly"}. The Logs tab shows why.</span>
          {tab !== "logs" && <Button size="sm" href={`/apps/${id}?tab=logs`}>View logs</Button>}
        </div>
      )}

      {tab === "overview" && <OverviewTab app={a} busy={busy} onAction={act} deployments={deployments.data?.items ?? null} deploymentsError={deployments.error} />}
      {tab === "logs" && <LogsTab app={a} />}
      {tab === "source" && <SourceTab app={a} onRestart={canBuild ? () => act("restart") : undefined} />}
      {tab === "env" && <EnvTab app={a} onRestart={canBuild ? () => act("restart") : undefined} />}
      {tab === "resources" && <ResourcesTab app={a} onSaved={reload} onRestart={canBuild ? () => act("restart") : undefined} />}
      {tab === "settings" && <SettingsTab app={a} onChanged={reload} onDelete={() => setConfirmDelete(true)} />}
      {app.error && <div className="mt-4"><ErrorBanner message={app.error} /></div>}

      {confirmDeploy && canBuild && (
        <Dialog title="Deploy app" onClose={() => setConfirmDeploy(false)} footer={(
          <>
            <Button onClick={() => setConfirmDeploy(false)}>Cancel</Button>
            <Button variant="primary" onClick={deploy}>Deploy</Button>
          </>
        )}>
          <p>
            {a.git
              ? <>Pull the latest <strong>{a.git.ref ?? "default branch"}</strong> from the repository, replace the app files with it and restart the app.</>
              : <>Restart the app with the current source and record a deployment.</>}
          </p>
          {a.git && <p className="mt-2 text-[var(--muted)]">Files you edited in the Source tab that also exist in the repository are overwritten.</p>}
        </Dialog>
      )}
      {confirmDelete && (
        <Dialog title="Delete app" onClose={() => setConfirmDelete(false)} footer={(
          <>
            <Button onClick={() => setConfirmDelete(false)} disabled={deleting}>Cancel</Button>
            <Button variant="danger" onClick={remove} loading={deleting}>Delete</Button>
          </>
        )}>
          <p>Delete <strong>{a.name}</strong>? The process is stopped and its source files, logs and environment variables are removed. This cannot be undone.</p>
        </Dialog>
      )}
    </Page>
  );
}
