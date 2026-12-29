// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { BadgeCheck, Ban, Box, ChevronDown, Layers, MoreVertical, Plus, Rocket, ShieldCheck } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, EmptyState, IconButton, Menu, Page, PageHeader, SkeletonText, StatusDot, Table, Tabs, copyText, toast, type Column } from "@/components/shell";
import { Card, ColumnChooser, ConfirmDialog, ErrorBox, KeyValues, RUN_MODELS_REASON, useCanRunModels, useFetch } from "../ui";
import { ObjectAccessButton, ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { AliasesDialog, DescriptionEditor, OwnerDialog, RenameDialog, TagsDialog } from "./dialogs";
import { LineageTab } from "./Lineage";
import { ModelPolicies } from "@/components/policies/ModelPolicies";
import {
  AliasChip, CopyButton, Description, EditPencil, SideRow, SideSection, StageBadge, TagChip, ago, dateTime, endpointHref, modelCrumbs, modelHref, modelPath,
  serveHref, useCatalogLocations, versionHref, type LineageRow, type ModelDetailData, type Version,
} from "./shared";

type TabId = "overview" | "details" | "permissions" | "policies" | "lineage";
const VERSION_COLUMNS = [
  { id: "status", label: "Status" }, { id: "registered", label: "Registered at" }, { id: "created_by", label: "Created by" }, { id: "tags", label: "Tags" },
  { id: "aliases", label: "Aliases" }, { id: "stage", label: "Stage" }, { id: "endpoints", label: "Active endpoints" }, { id: "comment", label: "Comment" },
];
const DEFAULT_VERSION_COLUMNS = ["status", "registered", "created_by", "aliases", "stage", "endpoints"];

function StatusIcon({ v }: { v: Version }) {
  const tone = v.status === "READY" ? "ok" : v.status === "FAILED_REGISTRATION" ? "err" : "info";
  return <span title={v.status_message || v.status.replace(/_/g, " ").toLowerCase()} className="inline-flex"><StatusDot tone={tone} /></span>;
}

export function ModelDetail() {
  const params = useParams<{ name: string }>();
  const name = decodeURIComponent(params.name);
  const router = useRouter();
  const search = useSearchParams();
  const raw = search.get("tab");
  const tab: TabId = raw === "details" || raw === "permissions" || raw === "policies" || raw === "lineage" ? raw : "overview";
  const [dialog, setDialog] = useState<null | "rename" | "delete" | "permissions" | "owner" | "tags">(null);
  const [editingDescription, setEditingDescription] = useState(false);
  const [aliasFor, setAliasFor] = useState<string | null>(null);
  const [cols, setCols] = useState(DEFAULT_VERSION_COLUMNS);
  const known = useCatalogLocations();
  const { data: loaded, error, reload } = useFetch<ModelDetailData>(modelPath(name), 10000);
  const lineage = useFetch<{ items: LineageRow[] }>(tab === "lineage" ? `${modelPath(name)}/lineage` : null);
  const data = loaded && loaded.name === name ? loaded : null;
  const canRun = useCanRunModels(); // serving a model runs its code on the server: refused (403) without code.execute

  if (!data) {
    return (
      <Page>
        <PageHeader title={name} icon={<Box />} iconHue="violet" breadcrumb={[{ label: "Models", href: "/models" }, { label: name }]} />
        {error ? <><ErrorBox>{error}</ErrorBox><div className="mt-3"><Button href="/models">Back to models</Button></div></> : <SkeletonText lines={6} />}
      </Page>
    );
  }
  const manage = data.can_manage;
  const setTab = (t: TabId) => router.replace(t === "overview" ? modelHref(name) : `${modelHref(name)}?tab=${t}`);
  const show = (id: string) => cols.includes(id);
  const cert = data.certification;
  const certify = async (status: "certified" | "deprecated" | null, done: string) => {
    try { await api(`${modelPath(name)}/certification`, { method: "PUT", body: JSON.stringify({ status }) }); toast.success(done); reload(); } catch (e) { toast.error(e); }
  };
  const link = typeof window === "undefined" ? "" : `${window.location.origin}${modelHref(name)}`;

  const versionColumns: Column<Version>[] = [
    ...(show("status") ? [{ key: "status", header: "Status", width: "76px", cell: (v: Version) => <StatusIcon v={v} /> }] : []),
    { key: "version", header: "Version", width: "112px", cell: (v) => <Link href={versionHref(name, v.version)} className="font-medium text-[var(--link)] hover:underline">Version {v.version}</Link> },
    ...(show("registered") ? [{ key: "registered", header: "Registered at", width: "130px", cell: (v: Version) => <span title={dateTime(v.creation_time)}>{ago(v.creation_time)}</span> }] : []),
    ...(show("created_by") ? [{ key: "created_by", header: "Created by", cell: (v: Version) => v.created_by_name ?? "-" }] : []),
    ...(show("tags") ? [{
      key: "tags", header: "Tags",
      cell: (v: Version) => Object.keys(v.tags).length
        ? <span className="flex items-center gap-1">{Object.entries(v.tags).slice(0, 2).map(([k, val]) => <TagChip key={k} k={k} v={val} max={120} />)}{Object.keys(v.tags).length > 2 && <Badge>+{Object.keys(v.tags).length - 2}</Badge>}</span> : "-",
    }] : []),
    ...(show("aliases") ? [{
      key: "aliases", header: "Aliases",
      cell: (v: Version) => (
        <span className="inline-flex items-center gap-1">
          {v.aliases.map((a) => <AliasChip key={a} alias={a} version={v.version} />)}
          <EditPencil label={`Edit aliases of version ${v.version}`} onClick={() => setAliasFor(v.version)} />
        </span>
      ),
    }] : []),
    ...(show("stage") ? [{ key: "stage", header: "Stage", width: "112px", cell: (v: Version) => <StageBadge stage={v.stage} /> }] : []),
    ...(show("endpoints") ? [{
      key: "endpoints", header: "Active endpoints",
      cell: (v: Version) => (v.active_endpoints.length ? v.active_endpoints.map((e, i) => <span key={e}>{i > 0 && ", "}<Link href={endpointHref(e)} className="text-[var(--link)] hover:underline">{e}</Link></span>) : "-"),
    }] : []),
    ...(show("comment") ? [{ key: "comment", header: "Comment", cell: (v: Version) => <span title={v.description}>{v.description || "-"}</span> }] : []),
  ];

  return (
    <Page>
      <PageHeader breadcrumb={modelCrumbs(data, known)} title={data.short_name} icon={<Box />} iconHue="violet"
        description={
          <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <span className="inline-flex items-center gap-1"><span className="mono text-[12px]">{name}</span><CopyButton text={name} label="Copy full model name" what="Name" /></span>
            {cert && <Badge tone={cert === "certified" ? "ok" : "warn"} icon={cert === "certified" ? <BadgeCheck /> : <Ban />}>{cert === "certified" ? "Certified" : "Deprecated"}</Badge>}
          </span>
        }
        actions={<>
          <Menu align="end" trigger={<IconButton label="More actions" icon={<MoreVertical />} />} items={[
            { label: "Rename", onSelect: () => setDialog("rename"), disabled: !manage },
            { label: "Permissions", onSelect: () => setDialog("permissions") },
            { type: "separator" },
            cert === "certified" ? { label: "Remove certified status", disabled: !manage, onSelect: () => certify(null, "Certified status removed") }
              : { label: "Mark as certified", disabled: !manage, onSelect: () => certify("certified", "Model marked as certified") },
            cert === "deprecated" ? { label: "Remove deprecated status", disabled: !manage, onSelect: () => certify(null, "Deprecated status removed") }
              : { label: "Mark as deprecated", disabled: !manage, onSelect: () => certify("deprecated", "Model marked as deprecated") },
            { type: "separator" },
            { label: "Delete", danger: true, disabled: !manage, onSelect: () => setDialog("delete") },
          ]} />
          <Menu align="end" trigger={<Button iconRight={<ChevronDown />}>Share</Button>} items={[
            { label: "Permissions", onSelect: () => setDialog("permissions") },
            { label: "Copy link", onSelect: () => void copyText(link, "Link") },
          ]} />
          <Button variant="primary" icon={<Rocket />} disabled={!data.latest_version || !canRun} title={canRun ? undefined : RUN_MODELS_REASON}
            onClick={() => router.push(serveHref(name, { version: data.latest_version ?? undefined }))}>Serve this model</Button>
        </>}
        tabs={<Tabs value={tab} onChange={setTab} tabs={[
          { value: "overview", label: "Overview" }, { value: "details", label: "Details" }, { value: "permissions", label: "Permissions" }, { value: "policies", label: "Policies" }, { value: "lineage", label: "Lineage" }]} />} />
      {error && <div className="mb-4"><ErrorBox>{error}</ErrorBox></div>}

      {tab === "overview" && (
        <div className="grid grid-cols-1 gap-6 xl:grid-cols-[minmax(0,1fr)_300px]">
          <div className="min-w-0 space-y-4">
            <section>
              <div className="mb-2 flex items-center gap-1"><h2 className="text-[13px] font-semibold leading-5">Description</h2><EditPencil label="Edit description" onClick={() => setEditingDescription(true)} disabled={editingDescription} /></div>
              {editingDescription
                ? <DescriptionEditor base={modelPath(name)} text={data.description} onClose={() => setEditingDescription(false)} onSaved={() => { setEditingDescription(false); reload(); }} />
                : <Description text={data.description} empty="No description. Add one to help others find and use this model." />}
            </section>

            <Card title="Versions" icon={<Layers />} hue="violet" flush right={<ColumnChooser columns={VERSION_COLUMNS} visible={cols} onChange={setCols} />}>
              <Table columns={versionColumns} rows={data.versions} rowKey={(v) => v.version}
                empty={<EmptyState compact art="data" title="There are no registered model versions yet"
                  description="Open an experiment run that logged a model and choose Register model."
                  action={<Button href="/experiments">Go to experiments</Button>} />} />
            </Card>
          </div>

          <aside className="grid min-w-0 content-start gap-x-8 sm:grid-cols-2 xl:block">
            <SideSection title="About this model">
              <SideRow label="Owner"><span className="inline-flex items-center gap-1">{data.owner_name ?? "Unknown"}<EditPencil label="Change owner" onClick={() => setDialog("owner")} disabled={!manage} /></span></SideRow>
              <SideRow label="Created">{dateTime(data.creation_time)}</SideRow>
              <SideRow label="Modified">{ago(data.last_updated_time)}</SideRow>
              <SideRow label="Versions">{data.version_count}</SideRow>
              {data.location && <SideRow label="Location">{data.location}</SideRow>}
            </SideSection>
            <SideSection title="Aliases">
              {Object.keys(data.aliases).length === 0 ? <div className="text-[var(--muted)]">No aliases. Use the pencil in the Aliases column to add one.</div> : (
                <ul className="space-y-1.5">{Object.entries(data.aliases).map(([a, v]) => <li key={a} className="flex flex-wrap items-center gap-2"><AliasChip alias={a} /><span className="text-[var(--muted)]">points to</span><Link href={versionHref(name, v)} className="text-[var(--link)] hover:underline">Version {v}</Link></li>)}</ul>
              )}
            </SideSection>
            <SideSection title="Serving">
              {data.endpoints.length === 0 ? <div className="text-[var(--muted)]">No endpoint serves this model.</div> : (
                <ul className="space-y-1">{data.endpoints.map((e) => <li key={e}><Link href={endpointHref(e)} className="text-[var(--link)] hover:underline">{e}</Link></li>)}</ul>
              )}
            </SideSection>
            <SideSection title="Tags" action={Object.keys(data.tags).length ? <EditPencil label="Edit tags" onClick={() => setDialog("tags")} /> : undefined}>
              {Object.keys(data.tags).length === 0
                ? <Button size="sm" icon={<Plus />} onClick={() => setDialog("tags")}>Add tags</Button>
                : <div className="flex flex-wrap gap-2">{Object.entries(data.tags).map(([k, v]) => <TagChip key={k} k={k} v={v} max={260} />)}</div>}
            </SideSection>
          </aside>
        </div>
      )}

      {tab === "details" && (
        <Card title="About this model" icon={<Box />} hue="violet" className="max-w-[820px]">
          <KeyValues rows={[
            ["Full name", <span key="n" className="mono text-[12px]">{name}</span>], ["Location", data.location ?? "Workspace registry"], ["Created at", dateTime(data.creation_time)],
            ["Owner", data.owner_name ?? "Unknown"], ["Updated at", dateTime(data.last_updated_time)], ["Versions", String(data.version_count)], ["Latest version", data.latest_version ?? "-"],
            ["Status", cert === "certified" ? "Certified" : cert === "deprecated" ? "Deprecated" : "None"],
          ]} />
        </Card>
      )}

      {tab === "permissions" && (
        <Card title="Who can use this model" icon={<ShieldCheck />} hue="amber" className="max-w-[760px]">
          <p className="mb-3 text-[var(--muted)]">Who can read, edit and manage this model, including the people and groups inherited access and deny rules reach.</p>
          <ObjectAccessButton kind="registered-model" objectId={name} title={name} />
        </Card>
      )}

      {tab === "policies" && <ModelPolicies kind="registered-model" object={name} />}

      {tab === "lineage" && <LineageTab model={name} rows={lineage.data?.items ?? null} error={lineage.error} />}

      {aliasFor && <AliasesDialog name={name} version={aliasFor} modelAliases={data.aliases} onClose={() => setAliasFor(null)} onSaved={() => { setAliasFor(null); reload(); }} />}
      {dialog === "tags" && <TagsDialog base={modelPath(name)} tags={data.tags} onClose={() => setDialog(null)} onSaved={() => { setDialog(null); reload(); }} />}
      {dialog === "owner" && <OwnerDialog name={name} owner={data.owner} onClose={() => setDialog(null)} onDone={() => { setDialog(null); reload(); }} />}
      {dialog === "rename" && <RenameDialog name={name} onClose={() => setDialog(null)} onDone={(n) => { setDialog(null); router.replace(modelHref(n)); }} />}
      {dialog === "permissions" && <ObjectAccessDialog open kind="registered-model" objectId={name} title={name} onClose={() => setDialog(null)} />}
      {dialog === "delete" && (
        <ConfirmDialog title="Delete model?" confirmLabel="Delete"
          message={<>This permanently deletes <b className="text-[var(--text)]">{name}</b> and all {data.version_count} of its versions.</>}
          onCancel={() => setDialog(null)}
          onConfirm={async () => { await api(modelPath(name), { method: "DELETE" }); toast.success("Model deleted"); router.push("/models"); }} />
      )}
    </Page>
  );
}
