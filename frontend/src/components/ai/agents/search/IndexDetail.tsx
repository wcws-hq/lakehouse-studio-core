// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState, type ReactNode } from "react";
import { useRouter } from "next/navigation";
import { RefreshCw, ScanSearch, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { Button, EmptyState, PageHeader, Skeleton, Table, Tabs, toast } from "@/components/shell";
import { useFetch } from "@/components/admin/ui";
import ConfirmDialog from "@/components/compute/ConfirmDialog";
import { ErrorState } from "@/components/ml/experiments/parts";
import { fmtDate } from "@/components/ai/gateway/ui";
import { ObjectAccessButton } from "@/components/rbac/ObjectAccessDialog";
import DocumentsPanel from "./DocumentsPanel";
import { NEEDS_WRITE, useCanWrite } from "./access";
import QueryPlayground from "./QueryPlayground";
import { StatusCell } from "./StatusCell";
import { sourceLabel, type Preview, type VectorIndex } from "./types";
import { usePoll } from "./usePoll";

type TabId = "query" | "documents" | "preview";

function Stat({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="min-w-0">
      <div className="text-[12px] text-[var(--muted)]">{label}</div>
      <div className="mt-0.5 truncate font-medium">{children}</div>
    </div>
  );
}

const cell = (v: unknown) => (v === null || v === undefined ? "" : typeof v === "string" ? v : JSON.stringify(v));

function PreviewPanel({ name, building }: { name: string; building: boolean }) {
  const { data, error, reload } = useFetch<Preview>(`/api/vector/indexes/${encodeURIComponent(name)}/preview?limit=20`, building ? 3000 : 0);
  if (error) return <ErrorState title="Could not load the preview" message={error} onRetry={reload} />;
  return (
    <div className="overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--panel)] shadow-[var(--shadow-card)]">
      <Table
        rows={data?.rows ?? []} rowKey={(_, i) => String(i)} loading={!data}
        columns={(data?.columns ?? ["Loading"]).map((c, ci) => ({ key: `${ci}`, header: c, width: "220px", cell: (r: unknown[]) => <span title={cell(r[ci])}>{cell(r[ci])}</span> }))}
        empty={<EmptyState compact art="data" title="Nothing indexed yet" description="Rows appear here once the index has content." />}
      />
    </div>
  );
}

export default function IndexDetail({ name }: { name: string }) {
  const router = useRouter();
  const grace = useRef(0);
  const path = `/api/vector/indexes/${encodeURIComponent(name)}`;
  const idx = usePoll<VectorIndex>(path, 1500, (d) => d.status === "building" || Date.now() < grace.current);
  const [tab, setTab] = useState<TabId>("query");
  const [syncing, setSyncing] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const canWrite = useCanWrite();

  const i = idx.data;
  const isDocs = i?.source.kind === "documents";
  const building = i?.status === "building";

  /** An upload or delete flips the index into "building" on the server a moment later: keep polling briefly so the bar shows up. */
  function changed() {
    grace.current = Date.now() + 6000;
    idx.reload();
  }

  async function sync() {
    setSyncing(true);
    try { await api(`${path}/sync`, { method: "POST" }); toast.success("Sync started"); changed(); } catch (e) { toast.error(e); } finally { setSyncing(false); }
  }

  const tabs = [{ value: "query" as const, label: "Query" }, ...(isDocs ? [{ value: "documents" as const, label: "Documents", count: i?.doc_count }] : []), { value: "preview" as const, label: "Preview" }];

  return (
    <div className="mt-1">
      <PageHeader
        breadcrumb={[{ label: "Compute", href: "/compute" }, { label: "AI Search", href: "/compute/ai-search" }, { label: name }]}
        icon={<ScanSearch />} iconHue="cyan"
        title={name} description={i?.description || undefined}
        actions={i && <>
          <ObjectAccessButton kind="vector-index" objectId={name} title={name} label="Share" />
          {!isDocs && <Button icon={<RefreshCw />} loading={syncing} disabled={building || !canWrite} onClick={sync} title={canWrite ? "Re-read the source table and embed new and changed rows" : NEEDS_WRITE}>Sync</Button>}
          <Button variant="danger" icon={<Trash2 />} disabled={!canWrite} title={canWrite ? undefined : NEEDS_WRITE} onClick={() => setDeleting(true)}>Delete</Button>
        </>}
      />
      {idx.error && !i && <ErrorState title="Could not load this index" message={idx.error} onRetry={idx.reload} />}
      {!i && !idx.error && <div role="status" aria-label="Loading index" className="space-y-4"><Skeleton className="h-36 w-full" /><Skeleton className="h-8 w-64" /><Skeleton className="h-40 w-full" /></div>}
      {i && (
        <>
          {i.status === "error" && <div className="mb-4"><ErrorState compact title="The index failed to build" message={i.error ?? "The index failed to build."} /></div>}
          <div className="mb-5 grid gap-x-6 gap-y-4 rounded-xl border border-[var(--line)] bg-[var(--panel)] p-4 shadow-[var(--shadow-card)]" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(210px, 1fr))" }}>
            <Stat label="Status"><StatusCell index={i} /></Stat>
            <Stat label="Source"><span title={sourceLabel(i.source)}>{i.source.kind === "table" ? sourceLabel(i.source) : `Documents (${i.doc_count})`}</span></Stat>
            <Stat label="Embedding model"><span title={i.embedding.source === "ollama" ? "Ollama" : "AI Gateway"}>{i.embedding.model}</span></Stat>
            <Stat label="Dimension"><span className="tnum">{i.dimension.toLocaleString()}</span></Stat>
            <Stat label={isDocs ? "Chunks" : "Rows"}><span className="tnum">{i.row_count.toLocaleString()}</span></Stat>
            <Stat label="Search">{i.hybrid ? "Hybrid (vector and full text)" : "Vector"}</Stat>
            {isDocs
              ? <Stat label="Chunking">{i.chunk_size} characters, {i.chunk_overlap} overlap</Stat>
              : <Stat label="Text column">{i.source.text_column}{i.source.id_column ? <span className="text-[var(--muted)]"> (id: {i.source.id_column})</span> : null}</Stat>}
            <Stat label="Last synced">{i.last_synced_at ? fmtDate(i.last_synced_at) : "Never"}</Stat>
            {!isDocs && i.source.metadata_columns.length > 0 && <Stat label="Metadata columns"><span title={i.source.metadata_columns.join(", ")}>{i.source.metadata_columns.join(", ")}</span></Stat>}
            <Stat label="Created"><span title={`${fmtDate(i.created_at)} by ${i.created_by}`}>{fmtDate(i.created_at)} by {i.created_by}</span></Stat>
          </div>
          <Tabs tabs={tabs} value={tab} onChange={setTab} className="mb-4" />
          {tab === "query" && <QueryPlayground index={i} />}
          {tab === "documents" && isDocs && <DocumentsPanel name={name} building={building} canWrite={canWrite} onChanged={changed} />}
          {tab === "preview" && <PreviewPanel name={name} building={building} />}
        </>
      )}
      {deleting && (
        <ConfirmDialog title="Delete index" confirmLabel="Delete" danger onClose={() => setDeleting(false)}
          onConfirm={async () => { await api(path, { method: "DELETE" }); toast.success(`Deleted index ${name}`); router.push("/compute/ai-search"); }}>
          Delete <strong>{name}</strong>? Its vectors and uploaded documents are removed. Source tables are not touched. Agents that use it will stop finding it.
        </ConfirmDialog>
      )}
    </div>
  );
}
