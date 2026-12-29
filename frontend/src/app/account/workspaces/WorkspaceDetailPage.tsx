// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useParams, useRouter } from "next/navigation";
import { useState } from "react";
import { ArrowUpRight, Building2, Copy, Info, Lock, Pause, Play, SlidersHorizontal, Trash2 } from "lucide-react";
import { EditableValue, LinkBtn, Page, Section, SectionSkeleton, SettingRow } from "@/components/admin/SettingsShell";
import { ErrorBanner, fmtTime, Toggle } from "@/components/admin/ui";
import { Badge, Button, EmptyState, IconButton, Tabs, toast, copyText } from "@/components/shell";
import { ColorPicker } from "@/components/env/ColorPicker";
import { EnvDot } from "@/components/env/EnvDot";
import { envHue } from "@/components/env/envColor";
import { useEnvironment } from "@/components/env/envStore";
import { openWorkspace, patchWorkspace, setSuspended, useWorkspace, type Workspace } from "@/components/account/WorkspaceApi";
import { WorkspaceStatus } from "@/components/account/WorkspaceBits";
import { WorkspaceDeleteDialog } from "@/components/account/WorkspaceDeleteDialog";
import { WorkspaceMembers } from "@/components/account/WorkspaceMembers";
import { WorkspaceSuspendDialog } from "@/components/account/WorkspaceSuspendDialog";
import { WorkspaceUsage } from "@/components/account/WorkspaceUsage";

const TABS = ["overview", "members", "usage"] as const;
type TabId = (typeof TABS)[number];
const LABELS: Record<TabId, string> = { overview: "Overview", members: "Members", usage: "Usage" };
const TRAIL = [{ label: "Workspaces", href: "/account/workspaces" }];

function Overview({ workspace: w, onChanged }: { workspace: Workspace; onChanged: () => void }) {
  const { refresh } = useEnvironment();
  const [deleting, setDeleting] = useState(false);
  const router = useRouter();

  /** Save one setting; the top bar's workspace list is refreshed too, because it shows names and colors. */
  async function save(patch: Parameters<typeof patchWorkspace>[1], done: string) {
    await patchWorkspace(w.slug, patch);
    toast.success(done);
    void refresh();
    onChanged();
  }

  return (
    <div className="max-w-[900px]">
      <Section title="Details" icon={<Info />} hue="blue">
        <SettingRow title="Name"><EditableValue value={w.name} empty="Unnamed" label="workspace name" onSave={(v) => save({ name: v.trim() }, "Name saved")} /></SettingRow>
        <SettingRow title="Description"><EditableValue value={w.description} empty="No description" label="description" onSave={(v) => save({ description: v.trim() }, "Description saved")} /></SettingRow>
        <SettingRow title="Slug" description="Used in URLs and file paths. It cannot be changed."><span className="mono">{w.slug}</span></SettingRow>
        <SettingRow title="Region" description="Where the workspace runs. All workspaces of this install run on this machine, so this is a tag.">
          <EditableValue value={w.region} empty="local" label="region" onSave={(v) => save({ region: v.trim() }, "Region saved")} />
        </SettingRow>
        <SettingRow title="Label" description="A free tag for grouping, such as a team or a cost center.">
          <EditableValue value={w.label} empty="No label" label="label" onSave={(v) => save({ label: v.trim() }, "Label saved")} />
        </SettingRow>
        <SettingRow title="Color"><ColorPicker value={w.color} onChange={(c) => void save({ color: c }, "Color saved").catch((e: unknown) => toast.error(e))} /></SettingRow>
        <SettingRow title="URL" description="The address of the workspace behind the proxy.">
          <span className="mono min-w-0 break-all text-[12px]">{w.url}</span>
          <IconButton label="Copy the workspace URL" icon={<Copy />} onClick={() => void copyText(w.url, "URL")} />
        </SettingRow>
        <SettingRow title="Created" description={`Owner: ${w.owner || "unknown"}`}><span>{fmtTime(w.created_at)}</span></SettingRow>
      </Section>
      <Section title="Access" icon={<Lock />} hue="violet">
        <SettingRow title="Restrict to assigned users" description="When on, only the members listed on the Members tab and account admins can enter this workspace. Everyone else is refused.">
          <Toggle label="Restrict to assigned users" checked={w.restrict_access} onChange={(v) => void save({ restrict_access: v }, v ? "Access restricted to members" : "Access opened to everyone").catch((e: unknown) => toast.error(e))} />
        </SettingRow>
      </Section>
      <Section title="Workspace settings" icon={<SlidersHorizontal />} hue="cyan">
        <SettingRow title="Protection, variables and connections"
          description={<>{w.protected ? "Protected. " : ""}{w.read_only ? "Read-only. " : ""}{w.deploy_freeze ? "Deploys are frozen. " : ""}{w.run_schedulers ? "Schedulers always on." : "Schedulers run on demand."} These are edited in the workspace settings.</>}>
          <LinkBtn href={`/settings/environments/${w.slug}`}>Open settings</LinkBtn>
        </SettingRow>
      </Section>
      <Section title="Danger zone" icon={<Trash2 />} hue="rose">
        <SettingRow title="Delete this workspace" description={w.is_default ? "The default workspace cannot be deleted. Make another workspace the default first." : "Stops the workspace and removes it from the account. Its data can be kept on disk or deleted with it."}>
          <Button variant="danger" icon={<Trash2 />} disabled={w.is_default} onClick={() => setDeleting(true)}>Delete workspace</Button>
        </SettingRow>
      </Section>
      {deleting && <WorkspaceDeleteDialog workspace={w} onClose={() => setDeleting(false)} onDeleted={() => router.push("/account/workspaces")} />}
    </div>
  );
}

export default function WorkspaceDetailPage() {
  const { slug } = useParams<{ slug: string }>();
  const { workspace: w, error, reload } = useWorkspace(slug);
  const { refresh } = useEnvironment();
  const [tab, setTab] = useState<TabId>("overview");
  const [suspending, setSuspending] = useState(false);
  const [busy, setBusy] = useState(false);

  async function run(action: () => Promise<unknown>) {
    setBusy(true);
    try {
      await action();
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  }

  if (error && !w) {
    return (
      <Page title="Workspace" trail={TRAIL} icon={<Building2 />} iconHue="blue">
        <EmptyState art="search" title="This workspace could not be loaded" description={error} action={<><Button onClick={reload}>Retry</Button><Button href="/account/workspaces">Back to workspaces</Button></>} />
      </Page>
    );
  }
  if (!w) return <Page title="Workspace" trail={TRAIL} icon={<Building2 />} iconHue="blue"><SectionSkeleton rows={4} /></Page>;

  return (
    <Page title={w.name} trail={TRAIL} icon={<Building2 />} iconHue={envHue(w.color)}
      description={<span className="inline-flex flex-wrap items-center gap-2"><EnvDot color={w.color} /><span className="mono">{w.slug}</span><WorkspaceStatus workspace={w} />{w.is_default && <Badge tone="info">Default</Badge>}</span>}
      right={<>
        <Button icon={<ArrowUpRight />} disabled={busy || w.suspended} title={w.suspended ? "Resume the workspace to open it" : undefined} onClick={() => void run(() => openWorkspace(w.slug))}>Open workspace</Button>
        {w.suspended
          ? <Button variant="primary" icon={<Play />} disabled={busy} onClick={() => void run(async () => { await setSuspended(w.slug, false); toast.success(`Workspace ${w.name} resumed`); void refresh(); reload(); })}>Resume</Button>
          : <Button icon={<Pause />} disabled={busy || w.is_default} title={w.is_default ? "The default workspace cannot be suspended" : undefined} onClick={() => setSuspending(true)}>Suspend</Button>}
      </>}>
      {error && <ErrorBanner onRetry={reload}>{error}</ErrorBanner>}
      <Tabs<TabId> className="mb-6" value={tab} onChange={setTab} tabs={TABS.map((t) => ({ value: t, label: LABELS[t], ...(t === "members" ? { count: w.member_count } : {}) }))} />
      {tab === "overview" && <Overview workspace={w} onChanged={reload} />}
      {tab === "members" && <WorkspaceMembers workspace={w} onChanged={reload} />}
      {tab === "usage" && <WorkspaceUsage workspace={w} />}
      {suspending && <WorkspaceSuspendDialog workspace={w} onClose={() => setSuspending(false)} onDone={reload} />}
    </Page>
  );
}
