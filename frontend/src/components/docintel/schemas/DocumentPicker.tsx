// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState, type DragEvent, type KeyboardEvent } from "react";
import { Check, FileText, Upload } from "lucide-react";
import { EmptyState, SearchInput, Skeleton, cx, toast } from "@/components/shell";
import { uploadDocument, useDebounced, useDocAccess, useFetch } from "../api";
import type { DocumentRecord, DocumentRow, Page } from "../types";
import { LoadError, StatusChip, fmtBytes, whenShort } from "../ui";

/**
 * Chooses one document of a project: drop a file or pick one from the computer (it is uploaded to the project), or choose among the documents
 * already there. Used to suggest a schema from a sample and to try a schema on a document.
 */
export function DocumentPicker({ projectId, value, onChange, disabled }: {
  projectId: string;
  value: DocumentRecord | null;
  onChange: (doc: DocumentRecord) => void;
  disabled?: boolean;
}) {
  const access = useDocAccess();
  const [q, setQ] = useState("");
  const dq = useDebounced(q);
  const list = useFetch<Page<DocumentRow>>(`/api/docintel/projects/${encodeURIComponent(projectId)}/documents?limit=25${dq ? `&q=${encodeURIComponent(dq)}` : ""}`);
  const [uploading, setUploading] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const canUpload = !!access?.run && !disabled && !uploading;

  async function upload(file: File) {
    setUploading(true);
    try {
      const doc = await uploadDocument(projectId, file);
      toast.success(`Uploaded ${doc.filename}`);
      list.reload();
      onChange(doc);
    } catch (e) {
      toast.error(e);
    } finally {
      setUploading(false);
    }
  }
  const onDrop = (e: DragEvent) => {
    e.preventDefault();
    setDragOver(false);
    const file = e.dataTransfer.files[0];
    if (file && canUpload) void upload(file);
  };
  const keys = (e: KeyboardEvent) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); if (canUpload) input.current?.click(); } };
  const rows = list.data?.items ?? [];

  return (
    <div className="flex flex-col gap-3">
      <div role="button" tabIndex={canUpload ? 0 : -1} aria-disabled={!canUpload} aria-label="Upload a document: drop a file here or press Enter to choose one"
        onClick={() => canUpload && input.current?.click()} onKeyDown={keys}
        onDragOver={(e) => { if (canUpload) { e.preventDefault(); setDragOver(true); } }} onDragLeave={() => setDragOver(false)} onDrop={onDrop}
        className={cx("flex cursor-pointer flex-col items-center gap-1 rounded-lg border border-dashed px-4 py-5 text-center outline-none focus-visible:shadow-[0_0_0_3px_var(--ring)]",
          dragOver ? "border-[var(--accent)] bg-[var(--accent-bg)]" : "border-[var(--control-border)] hover:border-[var(--muted)]", !canUpload && "cursor-not-allowed opacity-60")}>
        <Upload size={20} className="text-[var(--muted)]" aria-hidden />
        <span className="font-medium">{uploading ? "Uploading" : "Drop a document here, or choose a file"}</span>
        <span className="text-[12px] text-[var(--muted)]">{access && !access.run ? "Your role cannot upload documents." : "PDF, images, Office files and text. It is added to this project."}</span>
        <input ref={input} type="file" hidden aria-label="Choose a file to upload" onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ""; if (f) void upload(f); }} />
      </div>

      <div className="flex flex-col gap-2">
        <SearchInput value={q} onValueChange={setQ} placeholder="Search this project's documents" aria-label="Search documents" wrapperClassName="w-full" />
        {list.error ? <LoadError compact title="Documents could not be loaded" message={list.error} onRetry={list.reload} />
          : !list.data ? <div className="flex flex-col gap-1.5">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-10 rounded-md" />)}</div>
          : rows.length === 0 ? <EmptyState compact art="search" title={dq ? `No documents match "${dq}"` : "No documents in this project yet"} description={dq ? undefined : "Upload one above."} />
          : (
            <ul aria-label="Project documents" className="flex max-h-64 flex-col gap-1 overflow-auto">
              {rows.map((d) => {
                const on = value?.id === d.id;
                const unusable = d.status === "purged";
                return (
                  <li key={d.id}>
                    <button type="button" aria-pressed={on} disabled={disabled || unusable} onClick={() => onChange(d)}
                      className={cx("flex w-full cursor-pointer items-center gap-2.5 rounded-md border px-2.5 py-1.5 text-left disabled:cursor-not-allowed disabled:opacity-50",
                        on ? "border-[var(--accent-line)] bg-[var(--accent-bg)]" : "border-[var(--line)] hover:bg-[var(--hover)]")}>
                      <FileText size={16} className="shrink-0 text-[var(--muted)]" aria-hidden />
                      <span className="min-w-0 flex-1">
                        <span className="block truncate font-medium" title={d.filename}>{d.filename}</span>
                        <span className="block truncate text-[11px] text-[var(--muted)]">{d.pages ? `${d.pages} ${d.pages === 1 ? "page" : "pages"}, ` : ""}{fmtBytes(d.size)}, added {whenShort(d.created_at)}</span>
                      </span>
                      <StatusChip status={d.status} />
                      {on && <Check size={16} className="shrink-0 text-[var(--accent-text)]" aria-label="Selected" />}
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        {list.data && list.data.total > rows.length && <p className="text-[12px] text-[var(--muted)]">Showing the newest {rows.length} of {list.data.total}. Search to find another.</p>}
      </div>
    </div>
  );
}
