// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useParams, useRouter } from "next/navigation";
import { useState } from "react";
import { Database, Info, Play, Server, Square, Trash2 } from "lucide-react";
import { EditableValue, Page, Section, SectionSkeleton, SettingRow } from "@/components/admin/SettingsShell";
import { ErrorBanner, fmtTime } from "@/components/admin/ui";
import { Button, EmptyState, Tabs, toast } from "@/components/shell";
import { METASTORE_BUSY, MetastoreStatus } from "@/components/account/MetastoreBits";
import { MetastoreCatalogs, MetastoreLog, MetastorePermissions } from "@/components/account/MetastoreContents";
import { MetastoreDeleteDialog } from "@/components/account/MetastoreDeleteDialog";
import { MetastoreStopDialog } from "@/components/account/MetastoreStopDialog";
import { MetastoreWorkspaces } from "@/components/account/MetastoreWorkspaces";
import { patchMetastore, startMetastore, stopMetastore, useMetastore, type MetastoreDetail } from "@/components/account/MetastoreApi";

const TABS = ["overview", "workspaces", "catalogs", "permissions", "log"] as const;
type TabId = (typeof TABS)[number];
const LABELS: Record<TabId, string> = { overview: "Overview", workspaces: "Workspaces", catalogs: "Catalogs", permissions: "Permissions", log: "Log" };
const TRAIL = [{ label: "Metastores", href: "/account/metastores" }];

function Overview({ metastore: m, onChanged }: { metastore: MetastoreDetail; onChanged: () => void }) {
  const router = useRouter();
  const [deleting, setDeleting] = useState(false);

  async function save(patch: Parameters<typeof patchMetastore>[1], done: string) {
    await patchMetastore(m.id, patch);
    toast.success(done);
    onChanged();
  }

  return (
    <div className="max-w-[900px]">
      <Section title="Details" icon={<Info />} hue="blue">
        <SettingRow title="Name"><EditableValue value={m.name} empty="Unnamed" label="metastore name" onSave={(v) => save({ name: v.trim() }, "Name saved")} /></SettingRow>
        <SettingRow title="Comment"><EditableValue value={m.comment} empty="No comment" label="comment" onSave={(v) => save({ comment: v.trim() }, "Comment saved")} /></SettingRow>
        <SettingRow title="Region" description="Where the metastore runs. It runs on this machine, so this is a tag.">
          <EditableValue value={m.region} empty="local" label="region" onSave={(v) => save({ region: v.trim() }, "Region saved")} />
        </SettingRow>
        <SettingRow title="Owner" description="The account admin or team accountable for this metastore."><EditableValue value={m.owner} empty="Unknown" label="owner" onSave={(v) => save({ owner: v.trim() }, "Owner saved")} /></SettingRow>
        <SettingRow title="Created" description={`By ${m.created_by || "unknown"}`}><span>{fmtTime(m.created_at)}</span></SettingRow>
      </Section>
      <Section title="Server" icon={<Server />} hue="cyan">
        <SettingRow title="Address" description="Unity Catalog listens on this port on 127.0.0.1 only and has its own authorization switched off. Permissions are enforced by the workspaces."><span className="mono text-[12px]">{m.url}</span></SettingRow>
        <SettingRow title="Version"><span>{m.version ? `Unity Catalog ${m.version}` : "Unknown"}{m.java_major ? `, Java ${m.java_major}` : ""}</span></SettingRow>
        <SettingRow title="Storage" description="Metadata database, managed storage and table files of this metastore."><span className="mono break-all text-[12px]">{m.storage_root}</span></SettingRow>
        {m.notes.map((n) => <p key={n} className="border-b border-[var(--divider)] py-3 text-[var(--muted)] last:border-b-0">{n}</p>)}
      </Section>
      <Section title="Danger zone" icon={<Trash2 />} hue="rose">
        <SettingRow title="Delete this metastore"
          description={m.workspaces.length ? "Detach every workspace on the Workspaces tab first." : "Stops the server and removes its catalogs, tables and storage directory. This cannot be undone."}>
          <Button variant="danger" icon={<Trash2 />} disabled={m.workspaces.length > 0} onClick={() => setDeleting(true)}>Delete metastore</Button>
        </SettingRow>
      </Section>
      {deleting && <MetastoreDeleteDialog metastore={m} onClose={() => setDeleting(false)} onDeleted={() => router.push("/account/metastores")} />}
    </div>
  );
}

export default function MetastoreDetailPage() {
  const { id } = useParams<{ id: string }>();
  const { metastore: m, error, reload } = useMetastore(id);
  const [tab, setTab] = useState<TabId>("overview");
  const [busy, setBusy] = useState(false);
  const [stopping, setStopping] = useState(false);

  async function run(action: () => Promise<unknown>, done: string) {
    setBusy(true);
    try {
      await action();
      toast.success(done);
      reload();
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  }

  if (error && !m) {
    return (
      <Page title="Metastore" trail={TRAIL} icon={<Database />} iconHue="cyan">
        <EmptyState art="search" title="This metastore could not be loaded" description={error} action={<><Button onClick={reload}>Retry</Button><Button href="/account/metastores">Back to metastores</Button></>} />
      </Page>
    );
  }
  if (!m) return <Page title="Metastore" trail={TRAIL} icon={<Database />} iconHue="cyan"><SectionSkeleton rows={4} /></Page>;

  return (
    <Page title={m.name} trail={TRAIL} icon={<Database />} iconHue="cyan"
      description={<span className="inline-flex flex-wrap items-center gap-2"><span className="mono">port {m.port}</span><MetastoreStatus metastore={m} />{m.state === "running" && m.catalog_count !== null && <span>{m.catalog_count} {m.catalog_count === 1 ? "catalog" : "catalogs"}</span>}</span>}
      right={m.state === "running"
        ? <Button icon={<Square />} disabled={busy} onClick={() => (m.workspaces.length ? setStopping(true) : void run(() => stopMetastore(m.id), `Metastore ${m.name} stopped`))}>Stop</Button>
        : <Button variant="primary" icon={<Play />} disabled={busy || METASTORE_BUSY.includes(m.state)} onClick={() => void run(() => startMetastore(m.id), `Starting ${m.name}`)}>Start</Button>}>
      {error && <ErrorBanner onRetry={reload}>{error}</ErrorBanner>}
      <Tabs<TabId> className="mb-6" value={tab} onChange={setTab}
        tabs={TABS.map((t) => ({ value: t, label: LABELS[t], ...(t === "workspaces" ? { count: m.workspaces.length } : t === "catalogs" && m.state === "running" ? { count: m.catalogs.length } : {}) }))} />
      {tab === "overview" && <Overview metastore={m} onChanged={reload} />}
      {tab === "workspaces" && <MetastoreWorkspaces metastore={m} onChanged={reload} />}
      {tab === "catalogs" && <MetastoreCatalogs metastore={m} />}
      {tab === "permissions" && <MetastorePermissions metastore={m} />}
      {tab === "log" && <MetastoreLog metastore={m} onRefresh={reload} />}
      {stopping && <MetastoreStopDialog metastore={m} onClose={() => setStopping(false)} onStopped={reload} />}
    </Page>
  );
}
