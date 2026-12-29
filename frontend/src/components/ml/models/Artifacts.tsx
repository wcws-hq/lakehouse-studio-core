// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type ReactNode } from "react";
import { ChevronDown, ChevronRight, File, Folder as FolderIcon } from "lucide-react";
import { EmptyState, Skeleton } from "@/components/shell";
import { cx, useFetch } from "../ui";
import { ArtifactPreview, type Selected } from "../experiments/ArtifactPreview";
import { enc } from "./shared";

type Item = { path: string; name: string; is_dir: boolean; size: number | null };

function Listing({ runId, modelId, path, depth, selected, onSelect }: { runId: string; modelId: string; path: string; depth: number; selected: Selected | null; onSelect: (s: Selected) => void }) {
  const list = useFetch<{ items: Item[] }>(`/api/experiments/runs/${enc(runId)}/artifacts?${new URLSearchParams({ path, model_id: modelId })}`);
  const pad = { paddingLeft: 8 + depth * 16 };
  if (list.error) return <div style={pad} className="py-1 text-[12px] text-[var(--err)]">{list.error}</div>;
  if (!list.data) return <div style={pad} className="py-1.5 pr-3"><Skeleton className="h-3 w-24" /></div>;
  if (list.data.items.length === 0) return <div style={pad} className="py-1 text-[12px] text-[var(--muted)]">Empty</div>;
  return (
    <>
      {list.data.items.map((it) => it.is_dir
        ? <Dir key={it.path} label={it.name} depth={depth}><Listing runId={runId} modelId={modelId} path={it.path} depth={depth + 1} selected={selected} onSelect={onSelect} /></Dir>
        : (
          <button key={it.path} type="button" style={pad} title={it.path} onClick={() => onSelect({ modelId, path: it.path, size: it.size })}
            className={cx("flex h-7 w-full cursor-pointer items-center gap-2 truncate pr-2 text-left transition-colors hover:bg-[var(--hover)]", selected?.path === it.path && "bg-[var(--nav-active)] shadow-[inset_2px_0_0_var(--accent)]")}>
            <File size={16} className="shrink-0 text-[var(--muted)]" /><span className="truncate">{it.name}</span>
          </button>
        ))}
    </>
  );
}

function Dir({ label, depth, children }: { label: string; depth: number; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <div>
      <button type="button" style={{ paddingLeft: 8 + depth * 16 }} aria-expanded={open} onClick={() => setOpen(!open)}
        className="flex h-7 w-full cursor-pointer items-center gap-1 truncate pr-2 text-left transition-colors hover:bg-[var(--hover)]">
        {open ? <ChevronDown size={14} className="shrink-0 text-[var(--muted)]" /> : <ChevronRight size={14} className="shrink-0 text-[var(--muted)]" />}
        <FolderIcon size={16} className="shrink-0 text-[var(--accent-5)]" /><span className="truncate">{label}</span>
      </button>
      {open && children}
    </div>
  );
}

/** Files of the logged model behind a version, with a preview pane. */
export function ArtifactsTab({ runId, modelId }: { runId: string | null; modelId: string | null }) {
  const [selected, setSelected] = useState<Selected | null>(null);
  if (!runId || !modelId) return <EmptyState art="folder" title="No files" description="This version has no logged model files in the tracking server." />;
  return (
    <div className="grid min-h-[420px] grid-cols-[minmax(220px,340px)_minmax(0,1fr)] gap-4">
      <div className="max-h-[680px] overflow-auto rounded-lg border border-[var(--line)] bg-[var(--surface-1)] py-1">
        <Listing runId={runId} modelId={modelId} path="" depth={0} selected={selected} onSelect={setSelected} />
      </div>
      <div className="min-w-0 rounded-lg border border-[var(--line)] bg-[var(--panel)] p-4">
        {selected ? <ArtifactPreview runId={runId} file={selected} /> : <EmptyState compact art="folder" title="Select a file to preview" description="Images, CSV tables and text files such as MLmodel, JSON, YAML and source code can be previewed." />}
      </div>
    </div>
  );
}
