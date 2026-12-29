// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { BarChart3, Box, FileInput, FileSignature, MoreVertical, Plus, Rocket, Terminal } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, IconButton, Menu, Page, PageHeader, SkeletonText, Table, Tabs, toast, type BadgeTone, type Column } from "@/components/shell";
import { Card, CodeBlock, ConfirmDialog, ErrorBox, RUN_MODELS_REASON, fmtNum, useCanRunModels, useFetch } from "../ui";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { AliasesDialog, DescriptionEditor, StageDialog, TagsDialog } from "./dialogs";
import { ArtifactsTab } from "./Artifacts";
import { LineageTab } from "./Lineage";
import { UsageSnippets } from "./Usage";
import {
  AliasChip, CopyButton, Description, EditPencil, SideRow, SideSection, StageBadge, TagChip, ago, dateTime, endpointHref, modelCrumbs, modelHref, modelPath, runHref,
  serveHref, sizeText, useCatalogLocations, versionPath, type LineageRow, type ModelDetailData, type SigCol, type VersionDetailData,
} from "./shared";

type TabId = "overview" | "lineage" | "artifacts";
type Pair = [string, string | number];

const typeText = (c: SigCol) => (c.type === "tensor" && c["tensor-spec"] ? `tensor (${c["tensor-spec"].dtype}, shape [${c["tensor-spec"].shape.join(", ")}])` : c.type);
const statusTone = (status: string): BadgeTone => (status === "READY" ? "ok" : status === "FAILED_REGISTRATION" ? "err" : "info");
const statusText = (status: string) => (status === "READY" ? "Ready" : status.replace(/_/g, " ").toLowerCase());

const SIG_COLUMNS: Column<SigCol>[] = [
  { key: "name", header: "Name", cell: (c) => c.name ?? <span className="text-[var(--muted)]">unnamed</span> },
  { key: "type", header: "Type", cell: (c) => <span className="mono text-[12px]">{typeText(c)}</span> },
  { key: "required", header: "Required", width: "110px", cell: (c) => (c.required === undefined ? "-" : c.required ? "Yes" : "No") },
];

function SignatureCard({ data }: { data: VersionDetailData }) {
  const [side, setSide] = useState<"inputs" | "outputs">("inputs");
  const sig = data.signature;
  const cols = sig?.[side] ?? null;
  return (
    <Card title="Model version signature" icon={<FileSignature />} hue="cyan" flush>
      {!sig ? <div className="p-4 text-[var(--muted)]">This version has no logged signature.</div> : (
        <>
          <Tabs value={side} onChange={setSide} tabs={[{ value: "inputs", label: "Inputs" }, { value: "outputs", label: "Outputs" }]} className="px-4" />
          {!cols ? <div className="p-4 text-[var(--muted)]">No {side} are declared.</div> : <Table columns={SIG_COLUMNS} rows={cols} rowKey={(_, i) => String(i)} />}
        </>
      )}
    </Card>
  );
}

function isSplit(x: unknown): x is { columns: string[]; data: unknown[][] } {
  if (typeof x !== "object" || x === null || !("columns" in x) || !("data" in x)) return false;
  return Array.isArray(x.columns) && Array.isArray(x.data) && x.data.every(Array.isArray);
}

function PairTable({ head, rows }: { head: string; rows: Pair[] }) {
  const columns: Column<Pair>[] = [
    { key: "k", header: head, cell: (r) => <span title={r[0]}>{r[0]}</span> },
    { key: "v", header: "Value", cell: (r) => <span className="mono text-[12px]" title={String(r[1])}>{typeof r[1] === "number" ? fmtNum(r[1]) : r[1]}</span> },
  ];
  return <Table columns={columns} rows={rows} rowKey={(r) => r[0]} />;
}

export function VersionDetail() {
  const params = useParams<{ name: string; version: string }>();
  const name = decodeURIComponent(params.name);
  const version = decodeURIComponent(params.version);
  const router = useRouter();
  const search = useSearchParams();
  const raw = search.get("tab");
  const tab: TabId = raw === "lineage" || raw === "artifacts" ? raw : "overview";
  const [dialog, setDialog] = useState<null | "aliases" | "tags" | "stage" | "delete" | "permissions">(null);
  const [editingDescription, setEditingDescription] = useState(false);
  const known = useCatalogLocations();
  const { data: loaded, error, reload } = useFetch<VersionDetailData>(versionPath(name, version), 10000);
  const model = useFetch<ModelDetailData>(modelPath(name), 10000);
  const lineage = useFetch<{ items: LineageRow[] }>(tab === "lineage" ? `${modelPath(name)}/lineage` : null);
  const refresh = () => { reload(); model.reload(); };
  const data = loaded && loaded.name === name && loaded.version === version ? loaded : null;
  const canRun = useCanRunModels(); // serving a version runs its code on the server: refused (403) without code.execute
  const parts = name.split(".");
  const uc = parts.length === 3;
  const short = uc ? parts[2] : name;

  if (!data) {
    return (
      <Page>
        <PageHeader title={`${short} version ${version}`} icon={<Box />} iconHue="violet"
          breadcrumb={[{ label: "Models", href: "/models" }, { label: short, href: modelHref(name) }, { label: `Version ${version}` }]} />
        {error ? <><ErrorBox>{error}</ErrorBox><div className="mt-3"><Button href={modelHref(name)}>Back to model</Button></div></> : <SkeletonText lines={6} />}
      </Page>
    );
  }
  const m = model.data && model.data.name === name ? model.data : null;
  const modelAliases = m?.aliases ?? Object.fromEntries(data.aliases.map((a) => [a, version]));
  const aliases = Object.entries(modelAliases).filter(([, v]) => v === version).map(([a]) => a);
  const crumbModel = m ?? { name, short_name: short, catalog: uc ? parts[0] : null, schema: uc ? parts[1] : null };
  const run = data.run;
  const setTab = (t: TabId) => router.replace(t === "overview" ? `${modelHref(name)}/versions/${encodeURIComponent(version)}` : `${modelHref(name)}/versions/${encodeURIComponent(version)}?tab=${t}`);
  const lineageRows = lineage.data?.items.filter((r) => r.version === version) ?? null;
  const metrics: Pair[] = run ? Object.entries(run.metrics) : [];
  const runParams: Pair[] = run ? Object.entries(run.params) : [];
  const example = data.input_example;
  const exampleColumns: Column<unknown[]>[] = isSplit(example) ? example.columns.map((c, j) => ({ key: c, header: c, className: "mono", cell: (r) => String(r[j]) })) : [];

  return (
    <Page>
      <PageHeader breadcrumb={modelCrumbs(crumbModel, known, version)} title={`${short} version ${version}`} icon={<Box />} iconHue="violet"
        description={
          <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <span className="inline-flex items-center gap-1"><span className="mono text-[12px]">{`models:/${name}/${version}`}</span><CopyButton text={`models:/${name}/${version}`} label="Copy model URI" what="URI" /></span>
            <Badge tone={statusTone(data.status)} dot>{statusText(data.status)}</Badge>
            {data.stage !== "None" && <StageBadge stage={data.stage} />}
          </span>
        }
        actions={<>
          <Menu align="end" trigger={<IconButton label="More actions" icon={<MoreVertical />} />} items={[
            { label: "Edit aliases", onSelect: () => setDialog("aliases") },
            { label: "Change stage", onSelect: () => setDialog("stage") },
            { label: "Permissions", onSelect: () => setDialog("permissions") },
            { type: "separator" },
            { label: "Delete version", danger: true, onSelect: () => setDialog("delete") },
          ]} />
          <Button variant="primary" icon={<Rocket />} disabled={data.status !== "READY" || !canRun} title={canRun ? undefined : RUN_MODELS_REASON} onClick={() => router.push(serveHref(name, { version }))}>Serve this version</Button>
        </>}
        tabs={<Tabs value={tab} onChange={setTab} tabs={[{ value: "overview", label: "Overview" }, { value: "lineage", label: "Lineage" }, { value: "artifacts", label: "Artifacts" }]} />} />
      {(error || model.error) && <div className="mb-4"><ErrorBox>{error ?? model.error}</ErrorBox></div>}

      {tab === "overview" && (
        <div className="grid grid-cols-1 gap-6 xl:grid-cols-[minmax(0,1fr)_300px]">
          <div className="min-w-0 space-y-4">
            <section>
              <div className="mb-2 flex items-center gap-1"><h2 className="text-[13px] font-semibold leading-5">Description</h2><EditPencil label="Edit description" onClick={() => setEditingDescription(true)} disabled={editingDescription} /></div>
              {editingDescription
                ? <DescriptionEditor base={versionPath(name, version)} text={data.description} onClose={() => setEditingDescription(false)} onSaved={() => { setEditingDescription(false); refresh(); }} />
                : <Description text={data.description} empty="No description for this version." />}
            </section>

            <SignatureCard data={data} />

            {example != null && (
              <Card title="Input example" icon={<FileInput />} hue="emerald" flush={isSplit(example)}>
                {isSplit(example)
                  ? <Table columns={exampleColumns} rows={example.data} rowKey={(_, i) => String(i)} />
                  : <CodeBlock>{JSON.stringify(example, null, 2)}</CodeBlock>}
              </Card>
            )}

            <Card title="Model metrics" icon={<BarChart3 />} hue="amber" flush right={run ? <Link href={runHref(run.experiment_id, run.run_id)} className="text-[var(--link)] hover:underline">View run</Link> : undefined}>
              {!run ? <div className="p-4 text-[var(--muted)]">{data.run_id ? "The source run is no longer available." : "This version was not created from a run, so it has no logged metrics."}</div>
                : metrics.length === 0 && runParams.length === 0 ? <div className="p-4 text-[var(--muted)]">The source run logged no metrics or parameters.</div> : (
                  <div className="grid grid-cols-1 divide-[var(--divider)] 2xl:grid-cols-2 2xl:divide-x">
                    <div>
                      <h3 className="px-3 pb-1 pt-3 text-[12px] font-semibold uppercase tracking-wider text-[var(--muted)]">Metrics</h3>
                      {metrics.length === 0 ? <div className="px-3 pb-3 text-[var(--muted)]">No metrics</div> : <PairTable head="Metric" rows={metrics} />}
                    </div>
                    <div>
                      <h3 className="px-3 pb-1 pt-3 text-[12px] font-semibold uppercase tracking-wider text-[var(--muted)]">Parameters</h3>
                      {runParams.length === 0 ? <div className="px-3 pb-3 text-[var(--muted)]">No parameters</div> : <PairTable head="Parameter" rows={runParams} />}
                    </div>
                  </div>
                )}
            </Card>

            <Card title="Usage" icon={<Terminal />} hue="blue"><UsageSnippets data={data} /></Card>
          </div>

          <aside className="grid min-w-0 content-start gap-x-8 sm:grid-cols-2 xl:block">
            <SideSection title="About this model version">
              <SideRow label="Created by">{data.created_by_name ?? "Unknown"}</SideRow>
              <SideRow label="Created at">{dateTime(data.creation_time)}</SideRow>
              <SideRow label="Last modified">{ago(data.last_updated_time)}</SideRow>
              <SideRow label="Status"><Badge tone={statusTone(data.status)} dot>{statusText(data.status)}</Badge></SideRow>
              <SideRow label="Stage"><span className="inline-flex items-center gap-1"><StageBadge stage={data.stage} /><EditPencil label="Change stage" onClick={() => setDialog("stage")} /></span></SideRow>
              <SideRow label="Source run">{run ? <Link href={runHref(run.experiment_id, run.run_id)} className="text-[var(--link)] hover:underline">{run.name || run.run_id.slice(0, 8)}</Link> : "None"}</SideRow>
              <SideRow label="Size">{sizeText(data.size_bytes)}</SideRow>
              <SideRow label="Flavors">{data.flavors.length ? data.flavors.join(", ") : "-"}</SideRow>
              {data.python_version && <SideRow label="Python">{data.python_version}</SideRow>}
              {data.mlflow_version && <SideRow label="MLflow">{data.mlflow_version}</SideRow>}
            </SideSection>
            <SideSection title="Active serving endpoints">
              {data.active_endpoints.length === 0 ? <div className="text-[var(--muted)]">Model version not currently served</div>
                : <ul className="space-y-1">{data.active_endpoints.map((e) => <li key={e}><Link href={endpointHref(e)} className="text-[var(--link)] hover:underline">{e}</Link></li>)}</ul>}
            </SideSection>
            <SideSection title="Aliases" action={aliases.length ? <EditPencil label="Edit aliases" onClick={() => setDialog("aliases")} /> : undefined}>
              {aliases.length === 0 ? <Button size="sm" icon={<Plus />} onClick={() => setDialog("aliases")}>Add alias</Button>
                : <div className="flex flex-wrap gap-2">{aliases.map((a) => <AliasChip key={a} alias={a} version={version} />)}</div>}
            </SideSection>
            <SideSection title="Tags" action={Object.keys(data.tags).length ? <EditPencil label="Edit tags" onClick={() => setDialog("tags")} /> : undefined}>
              {Object.keys(data.tags).length === 0 ? <Button size="sm" icon={<Plus />} onClick={() => setDialog("tags")}>Add tags</Button>
                : <div className="flex flex-wrap gap-2">{Object.entries(data.tags).map(([k, v]) => <TagChip key={k} k={k} v={v} max={260} />)}</div>}
            </SideSection>
          </aside>
        </div>
      )}

      {tab === "lineage" && <LineageTab model={name} single rows={lineageRows} error={lineage.error} />}
      {tab === "artifacts" && <ArtifactsTab runId={data.run_id} modelId={data.model_id} />}

      {dialog === "aliases" && <AliasesDialog name={name} version={version} modelAliases={modelAliases} onClose={() => setDialog(null)} onSaved={() => { setDialog(null); refresh(); }} />}
      {dialog === "tags" && <TagsDialog base={versionPath(name, version)} tags={data.tags} onClose={() => setDialog(null)} onSaved={() => { setDialog(null); refresh(); }} />}
      {dialog === "stage" && <StageDialog name={name} version={version} current={data.stage} stages={m?.stages ?? ["None", "Staging", "Production", "Archived"]} onClose={() => setDialog(null)} onDone={() => { setDialog(null); refresh(); }} />}
      {dialog === "permissions" && <ObjectAccessDialog open kind="registered-model" objectId={name} title={name} onClose={() => setDialog(null)} />}
      {dialog === "delete" && (
        <ConfirmDialog title="Delete version?" confirmLabel="Delete"
          message={<>This permanently deletes version <b className="text-[var(--text)]">{version}</b> of {name}.</>}
          onCancel={() => setDialog(null)}
          onConfirm={async () => { await api(versionPath(name, version), { method: "DELETE" }); toast.success("Version deleted"); router.push(modelHref(name)); }} />
      )}
    </Page>
  );
}
