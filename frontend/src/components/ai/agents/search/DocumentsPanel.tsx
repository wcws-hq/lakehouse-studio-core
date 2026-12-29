// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState, type DragEvent } from "react";
import { FileText, Trash2, Upload } from "lucide-react";
import { API, api, responseError } from "@/app/lib";
import { Badge, Button, EmptyState, IconTile, IconButton, Table, cx, toast } from "@/components/shell";
import { useFetch } from "@/components/admin/ui";
import ConfirmDialog from "@/components/compute/ConfirmDialog";
import Notice from "@/components/compute/Notice";
import { fmtAgo, fmtBytes } from "@/components/ai/gateway/ui";
import type { IndexDocument } from "./types";

const ACCEPT = ".pdf,.docx,.pptx,.md,.markdown,.txt,.text,.csv,.log,.html,.htm";

async function upload(index: string, file: File): Promise<void> {
  const body = new FormData();
  body.append("file", file);
  const res = await fetch(`${API}/api/vector/indexes/${encodeURIComponent(index)}/documents`, { method: "POST", body });
  if (!res.ok) throw await responseError(res);
}

/** Documents of a document index: drop or pick files to upload, see their chunk counts and status, delete them. */
export default function DocumentsPanel({ name, building, canWrite, onChanged }: { name: string; building: boolean; canWrite: boolean; onChanged: () => void }) {
  const docs = useFetch<{ items: IndexDocument[] }>(`/api/vector/indexes/${encodeURIComponent(name)}/documents`, building ? 1500 : 0);
  const input = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const [uploading, setUploading] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<IndexDocument | null>(null);

  async function send(files: File[]) {
    if (files.length === 0) return;
    let uploaded = 0;
    for (const f of files) {
      setUploading(f.name);
      try { await upload(name, f); uploaded += 1; } catch (e) { toast.error(`${f.name}: ${(e as Error).message}`); }
      docs.reload();
      onChanged();
    }
    setUploading(null);
    if (uploaded > 0) toast.success(`Uploaded ${uploaded} file${uploaded === 1 ? "" : "s"}`);
  }

  const drop = (e: DragEvent) => { e.preventDefault(); setOver(false); if (canWrite) void send([...e.dataTransfer.files]); };

  return (
    <div>
      <div onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)} onDrop={drop}
        className={cx("mb-4 flex flex-col items-center gap-2 rounded-lg border border-dashed px-4 py-6 text-center transition-colors", over ? "border-[var(--accent)] bg-[var(--accent-bg)] shadow-[0_0_24px_-10px_var(--accent)]" : "border-[var(--control-border)] bg-[var(--surface-1)]")}>
        <IconTile icon={<Upload />} hue="violet" size="lg" />
        <div>Drop files here, or</div>
        <Button variant="primary" icon={<Upload />} loading={uploading !== null} disabled={!canWrite} onClick={() => input.current?.click()}>{uploading ? `Uploading ${uploading}` : "Upload files"}</Button>
        <input ref={input} type="file" multiple accept={ACCEPT} className="hidden" onChange={(e) => { void send([...(e.target.files ?? [])]); e.target.value = ""; }} />
        <div className="text-[12px] text-[var(--muted)]">PDF, DOCX, PPTX, Markdown, text, CSV and HTML, up to 50 MB each. Files are parsed, split into chunks and embedded.</div>
      </div>
      {docs.error && <Notice className="mb-3">{docs.error}</Notice>}
      {(docs.data || !docs.error) && (
        <Table
          loading={!docs.data}
          rows={docs.data?.items ?? []} rowKey={(d) => d.id}
          columns={[
            { key: "file", header: "File", width: "36%", cell: (d) => <span className="flex items-center gap-2" title={d.filename}><FileText size={14} className="shrink-0 text-[var(--muted)]" /><span className="truncate">{d.filename}</span></span> },
            { key: "size", header: "Size", width: "12%", cell: (d) => fmtBytes(d.size) },
            { key: "chunks", header: "Chunks", width: "10%", align: "right", cell: (d) => d.chunks.toLocaleString() },
            { key: "status", header: "Status", width: "16%", cell: (d) => (d.status === "ready" ? <Badge tone="ok" dot>Ready</Badge> : d.status === "building" ? <Badge tone="info" dot>Processing</Badge> : <span title={d.error ?? undefined}><Badge tone="err" dot>Error</Badge></span>) },
            { key: "added", header: "Added", width: "16%", cell: (d) => fmtAgo(d.added_at) },
            { key: "del", header: <span className="sr-only">Actions</span>, width: "40px", cell: (d) => <IconButton label={`Delete ${d.filename}`} size="sm" icon={<Trash2 />} disabled={!canWrite} onClick={() => setDeleting(d)} /> },
          ]}
          empty={<EmptyState compact art="folder" title="No documents yet" description="Upload files above. The index stays empty until you do." />}
        />
      )}
      {docs.data?.items.some((d) => d.status === "error") && <div className="mt-2 text-[12px] text-[var(--muted)]">Hover the Error badge to see why a file could not be indexed.</div>}
      {deleting && (
        <ConfirmDialog title="Delete document" confirmLabel="Delete" danger onClose={() => setDeleting(null)}
          onConfirm={async () => { await api(`/api/vector/indexes/${encodeURIComponent(name)}/documents/${encodeURIComponent(deleting.id)}`, { method: "DELETE" }); toast.success(`Deleted ${deleting.filename}`); docs.reload(); onChanged(); }}>
          Remove <strong>{deleting.filename}</strong> and its {deleting.chunks.toLocaleString()} chunks from this index?
        </ConfirmDialog>
      )}
    </div>
  );
}
