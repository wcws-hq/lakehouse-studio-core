// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useRef, useState } from "react";
import { CircleCheck, FileText, Files, FolderUp, X } from "lucide-react";
import { Button, EmptyState, Field, IconButton, IconTile, Input, Page, PageHeader, Select, Skeleton, cx, toast } from "@/components/shell";
import { useFetch } from "@/components/jobs/ui";
import { FooterBar } from "./FlowHeader";
import { Notice, Toggle, fmtBytes } from "./parts";
import { postFiles, type Progress } from "./upload";

type Tree = { catalogs: { name: string; schemas: { name: string; volumes: { name: string }[] }[] }[] };

/** Upload files of any format into a catalog volume. Nothing is parsed, the files are stored as they are. */
export default function VolumeUpload() {
  const tree = useFetch<Tree>("/api/catalog/tree");
  const picker = useRef<HTMLInputElement>(null);
  const [volume, setVolume] = useState<string | null>(null);
  const [folder, setFolder] = useState("");
  const [overwrite, setOverwrite] = useState(false);
  const [files, setFiles] = useState<File[]>([]);
  const [drag, setDrag] = useState(false);
  const [progress, setProgress] = useState<Progress | null>(null);
  const [done, setDone] = useState<{ volume: string; folder: string; names: string[] } | null>(null);

  const volumes = useMemo(() => (tree.data?.catalogs ?? []).flatMap((c) => c.schemas.flatMap((s) => s.volumes.map((v) => `${c.name}/${s.name}/${v.name}`))), [tree.data]);
  const chosen = volume ?? volumes[0] ?? null;
  const badFolder = folder.split("/").some((p) => p === ".." || p === ".");
  const add = (list: File[]) => {
    setFiles((cur) => [...cur, ...list.filter((f) => !cur.some((c) => c.name === f.name))]);
  };
  const busy = progress !== null;
  const pct = progress && progress.total ? Math.min(100, Math.round((progress.sent / progress.total) * 100)) : 0;
  const problem = !chosen ? "Choose a volume" : badFolder ? "A folder path cannot contain . or .." : files.length === 0 ? "Choose at least one file" : null;

  async function upload() {
    if (!chosen || problem) return;
    setProgress({ sent: 0, total: files.reduce((n, f) => n + f.size, 0), phase: "sending" });
    try {
      const q = new URLSearchParams({ path: folder.trim().replace(/^\/+|\/+$/g, ""), overwrite: String(overwrite) });
      const res = await postFiles<{ uploaded: string[] }>(`/api/catalog/volumes/${chosen.split("/").map(encodeURIComponent).join("/")}/files?${q}`, files, setProgress);
      setDone({ volume: chosen, folder: folder.trim(), names: res.uploaded });
      toast.success(`Uploaded ${res.uploaded.length} file${res.uploaded.length === 1 ? "" : "s"}`, { description: chosen.replaceAll("/", ".") });
    } catch (e) { toast.error(e); }
    finally { setProgress(null); }
  }

  const header = (
    <PageHeader icon={<FolderUp />} iconHue="cyan" title="Upload files to a volume" breadcrumb={[{ label: "Add data", href: "/ingestion" }, { label: "Volume" }]}
      description="Store files of any format, such as PDFs, images and CSVs, in a catalog volume. They are kept as they are." />
  );

  if (done) {
    const [c, s, v] = done.volume.split("/");
    return (
      <Page>
        {header}
        <div className="max-w-[760px] space-y-4">
          <div className="flex items-start gap-3 rounded-xl border border-[var(--accent-4-line)] bg-[var(--ok-bg)] p-4">
            <CircleCheck className="mt-0.5 shrink-0 text-[var(--ok)]" size={20} />
            <div className="min-w-0">
              <div className="font-semibold">{done.names.length} file{done.names.length === 1 ? "" : "s"} uploaded</div>
              <div className="mono mt-1 break-all">{c}.{s}.{v}{done.folder ? `/${done.folder.replace(/^\/+|\/+$/g, "")}` : ""}</div>
              <ul className="mt-2 text-[var(--muted)]">{done.names.map((n) => <li key={n} className="truncate">{n}</li>)}</ul>
            </div>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button variant="primary" href={`/catalog?obj=${c}/${s}/${v}`}>Open volume</Button>
            <Button onClick={() => { setDone(null); setFiles([]); }}>Upload more files</Button>
            <Button variant="ghost" href="/ingestion">Back to Add data</Button>
          </div>
        </div>
      </Page>
    );
  }

  return (
    <div className="flex min-h-full flex-col p-4">
      {header}
      <div className="max-w-[874px] space-y-5 pb-8">
        {tree.error && !tree.data && <Notice tone="err">{tree.error}</Notice>}
        {!tree.data && !tree.error && <div role="status" aria-label="Loading volumes" className="grid grid-cols-2 gap-4"><Skeleton className="h-14" /><Skeleton className="h-14" /></div>}
        {tree.data && volumes.length === 0 ? (
          <EmptyState art="folder" title="No volumes yet" description="A volume is a folder in a schema that stores files of any format. Create one in Catalog, then come back to upload files into it."
            action={<Button variant="primary" href="/catalog">Open Catalog</Button>} />
        ) : tree.data && (
          <>
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
              <Field label="Volume" required>
                <Select aria-label="Volume" value={chosen} onChange={setVolume} placeholder="Search by volume, catalog, or schema name"
                  options={volumes.map((v) => ({ value: v, label: v.replaceAll("/", ".") }))} />
              </Field>
              <Field label="Folder" hint="Optional path inside the volume. Missing folders are created." error={badFolder ? "A folder path cannot contain . or .." : undefined}>
                <Input aria-label="Folder" value={folder} onChange={(e) => setFolder(e.target.value)} placeholder="raw/2024" invalid={badFolder} />
              </Field>
            </div>
            <div role="button" tabIndex={busy ? -1 : 0} aria-label="Drop files here or press Enter to browse"
              onKeyDown={(e) => { if (!busy && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); picker.current?.click(); } }}
              onDragOver={(e) => { e.preventDefault(); if (!busy) setDrag(true); }} onDragLeave={() => setDrag(false)}
              onDrop={(e) => { e.preventDefault(); setDrag(false); const fs = [...e.dataTransfer.files]; if (!busy && fs.length) add(fs); }}
              className={cx("flex min-h-[220px] flex-col items-center justify-center gap-3 rounded-2xl border-2 border-dashed px-5 py-8 text-center outline-none transition-[border-color,background-color,box-shadow] focus-visible:border-[var(--focus)] focus-visible:shadow-[0_0_0_3px_var(--ring)]",
                drag ? "border-[var(--accent)] bg-[var(--accent-bg)] shadow-[0_0_40px_-12px_var(--accent)]" : "border-[var(--control-border)] bg-[var(--surface-1)] hover:border-[var(--muted)]")}>
              {busy ? (
                <div className="w-full max-w-[420px] space-y-3" aria-live="polite">
                  <div>{progress.phase === "sending" ? `Uploading ${pct}%` : "Saving the files"}</div>
                  <div className="h-1.5 overflow-hidden rounded-full bg-[var(--tag-bg)]" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}><div className="h-full rounded-full bg-[image:var(--grad-primary)]" style={{ width: `${pct}%` }} /></div>
                  <div className="text-[12px] text-[var(--muted)]">{fmtBytes(progress.sent)} of {fmtBytes(progress.total)}</div>
                </div>
              ) : (
                <>
                  <IconTile icon={<Files />} hue="cyan" size="lg" glow />
                  <div className="text-[16px] font-semibold leading-6">Drop one or more files here, or <button type="button" tabIndex={-1} onClick={() => picker.current?.click()} className="cursor-pointer text-[var(--link)] hover:underline">browse</button></div>
                  <div className="text-[var(--muted)]">Files of any format are stored as they are.</div>
                </>
              )}
              <input ref={picker} type="file" multiple hidden onChange={(e) => { const fs = [...(e.target.files ?? [])]; e.target.value = ""; if (fs.length) add(fs); }} />
            </div>
            {files.length > 0 && (
              <ul className="divide-y divide-[var(--divider)] rounded-xl border border-[var(--line)] bg-[var(--surface-1)]">
                {files.map((f) => (
                  <li key={f.name} className="flex items-center gap-2 px-3 py-1.5">
                    <FileText size={16} className="shrink-0 text-[var(--muted)]" />
                    <span className="min-w-0 flex-1 truncate">{f.name}</span>
                    <span className="shrink-0 text-[12px] text-[var(--muted)]">{fmtBytes(f.size)}</span>
                    <IconButton label={`Remove ${f.name}`} icon={<X />} size="sm" disabled={busy} onClick={() => setFiles(files.filter((x) => x !== f))} />
                  </li>
                ))}
              </ul>
            )}
            <Toggle checked={overwrite} onChange={setOverwrite} label="Overwrite files that already exist" hint="Without this, the upload stops when a file with the same name is already in the folder." />
          </>
        )}
      </div>
      <FooterBar note={problem && files.length > 0 ? problem : undefined}>
        <Button variant="link" href="/ingestion">Cancel</Button>
        <Button variant="primary" disabled={!!problem || busy} loading={busy} onClick={upload}>{files.length > 1 ? `Upload ${files.length} files` : "Upload"}</Button>
      </FooterBar>
    </div>
  );
}
