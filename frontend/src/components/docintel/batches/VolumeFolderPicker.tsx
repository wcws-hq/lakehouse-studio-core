// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo } from "react";
import { ChevronRight, File, Folder, FolderOpen } from "lucide-react";
import { EmptyState, Select, Skeleton, cx } from "@/components/shell";
import { useFetch } from "../api";
import { LoadError, Notice, fmtBytes } from "../ui";

type Tree = { catalogs: { name: string; schemas: { name: string; volumes: { name: string }[] }[] }[] };
type Entry = { name: string; is_dir: boolean; size: number | null; modified: string };
type Listing = { path: string; entries: Entry[] };

/** "catalog.schema.volume/folder/sub" as its volume ("catalog.schema.volume") and folder ("folder/sub"). */
function splitVolumePath(value: string): { volume: string; folder: string } {
  const slash = value.indexOf("/");
  return slash < 0 ? { volume: value, folder: "" } : { volume: value.slice(0, slash), folder: value.slice(slash + 1).replace(/\/+$/, "") };
}

/**
 * Chooses a folder of a catalog volume: pick the volume, then walk down its folders. `value` is the batch path form
 * `catalog.schema.volume/folder`; an empty value means nothing is chosen yet.
 */
export function VolumeFolderPicker({ value, onChange }: { value: string; onChange: (path: string) => void }) {
  const tree = useFetch<Tree>("/api/catalog/tree");
  const volumes = useMemo(() => (tree.data?.catalogs ?? []).flatMap((c) => c.schemas.flatMap((s) => s.volumes.map((v) => `${c.name}.${s.name}.${v.name}`))), [tree.data]);
  const { volume, folder } = splitVolumePath(value);
  const [c, s, v] = volume.split(".");
  const listing = useFetch<Listing>(volume && c && s && v
    ? `/api/catalog/volumes/${encodeURIComponent(c)}/${encodeURIComponent(s)}/${encodeURIComponent(v)}/files?path=${encodeURIComponent(folder)}` : null);
  const parts = folder.split("/").filter(Boolean);
  const go = (dir: string) => onChange(dir ? `${volume}/${dir}` : volume);

  if (tree.error) return <LoadError compact title="The volumes could not be loaded" message={tree.error} onRetry={tree.reload} />;
  if (!tree.data) return <Skeleton className="h-24 w-full rounded-lg" />;
  if (volumes.length === 0) return <Notice tone="info">There are no volumes yet. Create one in the Catalog and upload documents into it, then choose it here.</Notice>;

  const entries = listing.data?.entries ?? [];
  const dirs = entries.filter((e) => e.is_dir);
  const files = entries.filter((e) => !e.is_dir);
  return (
    <div className="flex flex-col gap-2">
      <Select aria-label="Volume" value={volume || null} placeholder="Choose a volume" className="w-full" onChange={(vol) => onChange(vol)}
        options={volumes.map((name) => ({ value: name, label: name }))} />
      {volume && (
        <div className="overflow-hidden rounded-lg border border-[var(--line)]">
          <nav aria-label="Folder" className="flex flex-wrap items-center gap-0.5 border-b border-[var(--divider)] bg-[var(--surface-1)] px-2 py-1.5 text-[13px]">
            <button type="button" onClick={() => go("")} className={cx("rounded px-1.5 py-0.5 hover:bg-[var(--hover)]", parts.length === 0 && "font-semibold")} aria-current={parts.length === 0 ? "location" : undefined}>{v}</button>
            {parts.map((p, i) => (
              <span key={`${i}:${p}`} className="flex items-center gap-0.5">
                <ChevronRight size={14} aria-hidden className="text-[var(--faint)]" />
                <button type="button" onClick={() => go(parts.slice(0, i + 1).join("/"))} className={cx("rounded px-1.5 py-0.5 hover:bg-[var(--hover)]", i === parts.length - 1 && "font-semibold")} aria-current={i === parts.length - 1 ? "location" : undefined}>{p}</button>
              </span>
            ))}
          </nav>
          <div className="max-h-[200px] overflow-auto">
            {listing.error ? <LoadError compact title="This folder could not be read" message={listing.error} onRetry={listing.reload} />
              : !listing.data ? <div role="status" aria-label="Loading folder" className="flex flex-col gap-1.5 p-2"><Skeleton className="h-6" /><Skeleton className="h-6" /></div>
              : dirs.length === 0 && files.length === 0 ? <EmptyState compact art="folder" title="This folder is empty" />
              : (
                <ul>
                  {dirs.map((d) => (
                    <li key={d.name}>
                      <button type="button" onClick={() => go([...parts, d.name].join("/"))} className="flex w-full items-center gap-2 px-3 py-1.5 text-left hover:bg-[var(--hover)]">
                        <Folder size={16} aria-hidden className="shrink-0 text-[var(--accent-text)]" /><span className="truncate">{d.name}</span>
                        <ChevronRight size={14} aria-hidden className="ml-auto shrink-0 text-[var(--faint)]" />
                      </button>
                    </li>
                  ))}
                  {files.map((f) => (
                    <li key={f.name} className="flex items-center gap-2 px-3 py-1.5 text-[var(--muted)]">
                      <File size={16} aria-hidden className="shrink-0" /><span className="truncate">{f.name}</span><span className="ml-auto shrink-0 text-[12px]">{fmtBytes(f.size)}</span>
                    </li>
                  ))}
                </ul>
              )}
          </div>
          <div className="flex items-center gap-1.5 border-t border-[var(--divider)] bg-[var(--surface-1)] px-3 py-1.5 text-[12px] text-[var(--muted)]">
            <FolderOpen size={14} aria-hidden />
            <span className="truncate">{listing.data ? `${files.length} file${files.length === 1 ? "" : "s"} and ${dirs.length} folder${dirs.length === 1 ? "" : "s"} here` : "Reading the folder"}</span>
          </div>
        </div>
      )}
    </div>
  );
}
