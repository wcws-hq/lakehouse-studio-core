// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { EllipsisVertical, FileText, Plus, RefreshCw, Table2 } from "lucide-react";
import { api } from "@/app/lib";
import { Button, EmptyState, IconButton, IconTile, Menu, SearchInput, Table, toast } from "@/components/shell";
import { useFetch } from "@/components/admin/ui";
import ConfirmDialog from "@/components/compute/ConfirmDialog";
import Notice from "@/components/compute/Notice";
import { ErrorState } from "@/components/ml/experiments/parts";
import { fmtAgo } from "@/components/ai/gateway/ui";
import CreateIndexDialog from "./CreateIndexDialog";
import { NEEDS_WRITE, useCanWrite } from "./access";
import { StatusCell } from "./StatusCell";
import { sourceLabel, type EmbeddingModels, type VectorIndex } from "./types";
import { usePoll } from "./usePoll";

export default function SearchPage() {
  const router = useRouter();
  const list = usePoll<{ items: VectorIndex[] }>("/api/vector/indexes", 1500, (d) => d.items.some((i) => i.status === "building"));
  const models = useFetch<EmbeddingModels>("/api/vector/embedding-models");
  const [creating, setCreating] = useState(false);
  const [deleting, setDeleting] = useState<VectorIndex | null>(null);
  const [q, setQ] = useState("");
  const canWrite = useCanWrite();

  const needle = q.trim().toLowerCase();
  const rows = (list.data?.items ?? []).filter((i) => !needle || `${i.name} ${i.description} ${sourceLabel(i.source)}`.toLowerCase().includes(needle));
  const notReady = models.data !== null && !models.data.ready;

  async function sync(i: VectorIndex) {
    try { await api(`/api/vector/indexes/${encodeURIComponent(i.name)}/sync`, { method: "POST" }); toast.success(`Sync started for ${i.name}`); list.reload(); } catch (e) { toast.error(e); }
  }

  return (
    <div className="mt-4">
      {notReady && (
        <Notice tone="warn" className="mb-4">
          <strong>No embedding model is available.</strong> Indexes cannot be built until one is. Add an embedding model in <Link href="/ai-gateway" className="text-[var(--link)] hover:underline">AI Gateway</Link>,
          or pull an Ollama embedding model such as <span className="mono">nomic-embed-text</span>. Existing indexes can still be queried if their model is reachable.
        </Notice>
      )}
      <div className="mb-3 flex items-center gap-2">
        <SearchInput value={q} onValueChange={setQ} placeholder="Search indexes" aria-label="Search indexes" wrapperClassName="w-[280px] max-w-full" />
        <Button className="ml-auto" icon={<Plus />} variant="primary" disabled={!canWrite} title={canWrite ? undefined : NEEDS_WRITE} onClick={() => setCreating(true)}>Create index</Button>
      </div>
      {list.error && !list.data && <ErrorState title="Could not load the indexes" message={list.error} onRetry={list.reload} />}
      {list.error && list.data && <Notice tone="warn" className="mb-3">The list could not be refreshed: {list.error}</Notice>}
      {(list.data || !list.error) && (
        <div className="overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--panel)] shadow-[var(--shadow-card)]">
          <Table
            rows={rows} rowKey={(i) => i.name} loading={!list.data} onRowClick={(i) => router.push(`/compute/ai-search/${encodeURIComponent(i.name)}`)}
            columns={[
              { key: "name", header: "Name", width: "16%", cell: (i) => (
                <span className="flex min-w-0 items-center gap-2.5">
                  <IconTile icon={i.source.kind === "table" ? <Table2 /> : <FileText />} hue={i.source.kind === "table" ? "cyan" : "violet"} size="xs" />
                  <Link href={`/compute/ai-search/${encodeURIComponent(i.name)}`} onClick={(e) => e.stopPropagation()} className="truncate font-medium text-[var(--link)] hover:underline" title={i.name}>{i.name}</Link>
                </span>
              ) },
              { key: "source", header: "Source", width: "16%", cell: (i) => (
                <span title={sourceLabel(i.source)}>
                  {i.source.kind === "table" ? <>Table <span className="mono text-[12px]">{sourceLabel(i.source)}</span></> : <>Documents <span className="text-[var(--muted)]">({i.doc_count})</span></>}
                </span>
              ) },
              { key: "model", header: "Embedding model", width: "15%", cell: (i) => <span title={`${i.embedding.model} (${i.embedding.source === "ollama" ? "Ollama" : "AI Gateway"})`}>{i.embedding.model}</span> },
              { key: "dim", header: "Dimension", width: "9%", align: "right", cell: (i) => <span className="tnum">{i.dimension.toLocaleString()}</span> },
              { key: "rows", header: "Rows", width: "7%", align: "right", cell: (i) => <span className="tnum">{i.row_count.toLocaleString()}</span> },
              { key: "status", header: "Status", width: "15%", cell: (i) => <StatusCell index={i} /> },
              { key: "sync", header: "Last synced", width: "12%", cell: (i) => (i.last_synced_at ? <span title={i.last_synced_at}>{fmtAgo(i.last_synced_at)}</span> : <span className="text-[var(--muted)]">Never</span>) },
              { key: "menu", header: <span className="sr-only">Actions</span>, width: "44px", cell: (i) => (
                <span onClick={(e) => e.stopPropagation()}>
                  <Menu align="end" trigger={<IconButton label={`Actions for ${i.name}`} size="sm" icon={<EllipsisVertical />} />} items={[
                    { label: "Open", href: `/compute/ai-search/${encodeURIComponent(i.name)}` },
                    ...(i.source.kind === "table" ? [{ label: "Sync now", icon: <RefreshCw />, disabled: i.status === "building" || !canWrite, onSelect: () => sync(i) }] : []),
                    { type: "separator" as const },
                    { label: "Delete", danger: true, disabled: !canWrite, onSelect: () => setDeleting(i) },
                  ]} />
                </span>
              ) },
            ]}
            empty={needle
              ? <EmptyState compact art="search" title="No indexes match that search" description="Try another name or source." action={<Button onClick={() => setQ("")}>Clear search</Button>} />
              : <EmptyState art="search" title="No indexes yet"
                description="An index embeds a table column or uploaded documents so agents, MCP clients and your own code can search them by meaning."
                action={canWrite ? <Button variant="primary" icon={<Plus />} onClick={() => setCreating(true)}>Create index</Button> : undefined} />}
          />
        </div>
      )}
      {creating && (
        <CreateIndexDialog models={models.data} modelsError={models.error} onClose={() => setCreating(false)}
          onCreated={(i) => { setCreating(false); router.push(`/compute/ai-search/${encodeURIComponent(i.name)}`); }} />
      )}
      {deleting && (
        <ConfirmDialog title="Delete index" confirmLabel="Delete" danger onClose={() => setDeleting(null)}
          onConfirm={async () => { await api(`/api/vector/indexes/${encodeURIComponent(deleting.name)}`, { method: "DELETE" }); toast.success(`Deleted index ${deleting.name}`); list.reload(); }}>
          Delete <strong>{deleting.name}</strong>? Its vectors and uploaded documents are removed. Source tables are not touched. Agents that use it will stop finding it.
        </ConfirmDialog>
      )}
    </div>
  );
}
