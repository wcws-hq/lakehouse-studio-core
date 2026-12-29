// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { BookOpen, FileText } from "lucide-react";
import { Badge, Button, IconTile, Skeleton, Table, cx, hueColor } from "@/components/shell";
import { fmtTime, useFetch } from "@/components/jobs/ui";
import { ResourceTree } from "./Explorer";
import ResourceDetail, { TYPE_LABEL } from "./ResourceDetail";
import { RUN_DENIED, TYPE_HUE, type Project, type Resource, type ResourceType } from "./types";

const DOC_TYPES: ResourceType[] = ["model", "seed", "snapshot", "source"];
const STATS: { label: string; key: ResourceType }[] = [{ label: "Models", key: "model" }, { label: "Seeds", key: "seed" }, { label: "Sources", key: "source" }, { label: "Tests", key: "test" }];

type DocItem = Resource & { catalog_type: string | null; documented_columns: number };
type DocsPayload = {
  items: DocItem[];
  doc_blocks: { name: string; contents: string; path: string }[];
  has_catalog: boolean;
  catalog_generated_at: string | null;
  manifest_generated_at: string;
};

function Overview({ docs, project, canRun, onSelect, onGenerate }: { docs: DocsPayload; project: Project | null; canRun: boolean; onSelect: (uid: string) => void; onGenerate: () => void }) {
  const columns = docs.items.reduce((n, i) => n + (i.column_count ?? 0), 0);
  const documented = docs.items.reduce((n, i) => n + i.documented_columns, 0);
  const pct = columns ? Math.round((documented / columns) * 100) : 0;
  return (
    <div className="max-w-4xl overflow-auto p-4">
      <div className="mb-1 flex items-center gap-3">
        <IconTile icon={<BookOpen />} hue="blue" size="md" />
        <h2 className="text-[16px] font-semibold leading-6">{project?.name ?? "Project"} documentation</h2>
        <Button className="ml-auto" size="sm" icon={<BookOpen />} disabled={!canRun} title={canRun ? undefined : RUN_DENIED} onClick={onGenerate}>Generate docs</Button>
      </div>
      <p className="mb-5 text-[var(--muted)]">
        Built from the dbt manifest{docs.has_catalog ? " and catalog" : ""}. Manifest generated {fmtTime(Date.parse(docs.manifest_generated_at))}
        {docs.has_catalog && docs.catalog_generated_at ? `, catalog generated ${fmtTime(Date.parse(docs.catalog_generated_at))}` : ". Column types appear after you run dbt docs generate"}.
      </p>
      <div className="mb-6 grid grid-cols-2 gap-3 md:grid-cols-4">
        {STATS.map((s) => (
          <div key={s.key} className="relative overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-4 shadow-[var(--shadow-card)]">
            <span aria-hidden className="absolute inset-x-0 top-0 h-px" style={{ background: `linear-gradient(90deg, transparent, ${hueColor(TYPE_HUE[s.key])}, transparent)` }} />
            <div className="text-[22px] font-semibold leading-7 tabular-nums">{project?.counts[s.key] ?? "-"}</div>
            <div className="text-[var(--muted)]">{s.label}</div>
          </div>
        ))}
      </div>
      <h3 className="mb-1 text-[14px] font-semibold leading-6">Documentation coverage</h3>
      <div className="mb-2 h-1.5 max-w-md overflow-hidden rounded-full bg-[var(--tag-bg)]" role="progressbar" aria-label="Columns with descriptions" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
        <div className="h-full rounded-full bg-[image:var(--grad-primary)]" style={{ width: `${pct}%` }} />
      </div>
      <p className="mb-5">{documented} of {columns} columns have descriptions. {docs.items.filter((i) => !i.description).length} resources have no description.</p>
      <h3 className="mb-1 text-[14px] font-semibold leading-6">Resources</h3>
      <Table className="mb-6" rows={docs.items} rowKey={(i) => i.unique_id} onRowClick={(i) => onSelect(i.unique_id)} columns={[
        { key: "name", header: "Name", width: "30%", cell: (i) => <span className="mono text-[var(--link)]">{i.name}</span> },
        { key: "type", header: "Type", width: "110px", cell: (i) => <Badge>{TYPE_LABEL[i.resource_type]}</Badge> },
        { key: "desc", header: "Description", cell: (i) => (i.description ? i.description.split("\n")[0] : <span className="text-[var(--muted)]">-</span>) },
      ]} />
      {docs.doc_blocks.length > 0 && (
        <>
          <h3 className="mb-2 text-[14px] font-semibold leading-6">Doc blocks</h3>
          {docs.doc_blocks.map((b) => (
            <div key={b.name} className="mb-3 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-4">
              <div className="mb-1 flex items-center gap-3"><FileText size={14} className="text-[var(--muted)]" /><span className="mono font-semibold">{b.name}</span><span className="mono text-[12px] text-[var(--muted)]">{b.path}</span></div>
              <p className="whitespace-pre-wrap leading-5">{b.contents}</p>
            </div>
          ))}
        </>
      )}
    </div>
  );
}

export default function Docs({ project, selected, onSelect, canRun, onGenerate, refresh }: {
  project: Project | null; selected: string | null; onSelect: (uid: string | null) => void; canRun: boolean; onGenerate: () => void; refresh: number;
}) {
  const { data: docs, error } = useFetch<DocsPayload>(`/api/dbt/docs?v=${refresh}`);
  if (error) return <div role="alert" className="m-4 rounded-lg border border-[var(--err)] bg-[var(--err-bg)] px-3 py-2">{error}</div>;
  if (!docs) {
    return (
      <div role="status" aria-label="Loading documentation" className="flex h-full min-h-0">
        <div className="w-[300px] shrink-0 space-y-2 border-r border-[var(--divider)] p-3">{Array.from({ length: 8 }, (_, i) => <Skeleton key={i} className="h-5" style={{ width: `${88 - (i % 3) * 14}%` }} />)}</div>
        <div className="flex-1 space-y-3 p-4"><Skeleton className="h-6 w-64" /><Skeleton className="h-3 w-2/3" /><Skeleton className="h-24 w-full max-w-4xl" /></div>
      </div>
    );
  }
  return (
    <div className="flex h-full min-h-0 max-md:flex-col">
      <div className="flex h-full flex-col border-r border-[var(--divider)] max-md:h-2/5 max-md:border-b max-md:border-r-0">
        <button type="button" onClick={() => onSelect(null)} className={cx("h-10 cursor-pointer border-b border-[var(--divider)] px-3 text-left font-semibold hover:bg-[var(--hover)]", selected === null && "text-[var(--accent-text)] shadow-[inset_2px_0_0_var(--accent)]")}>Project overview</button>
        <div className="min-h-0 flex-1"><ResourceTree className="border-r-0 max-md:w-full" title="Resources" resources={docs.items} types={DOC_TYPES} selected={selected} onSelect={onSelect} showStatus={false} /></div>
      </div>
      <div className="min-w-0 flex-1 overflow-auto">
        {selected
          ? <ResourceDetail uid={selected} docs onSelect={onSelect} onRun={() => undefined} />
          : <Overview docs={docs} project={project} canRun={canRun} onSelect={onSelect} onGenerate={onGenerate} />}
      </div>
    </div>
  );
}
