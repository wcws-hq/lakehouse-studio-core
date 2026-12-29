// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import { FolderOpen, Link2, UploadCloud } from "lucide-react";
import { Badge, Button, IconTile, toast } from "@/components/shell";
import { Check } from "@/components/admin/ui";
import { projectHref } from "../ProjectShell";
import { fmtBytes } from "../ui";
import type { ProjectRecord } from "../types";
import type { UploadRules } from "./useUploads";

/** True when the project has at least one default configuration, so "process after upload" does more than parse. */
export function hasDefaults(project: ProjectRecord): boolean {
  const s = project.settings;
  return !!(s.default_schema || s.default_taxonomy || s.default_policy);
}

/**
 * Drag and drop of files anywhere on the page. `dragging` is true while files are held over the window (it drives the full-area overlay);
 * a drop hands the files to `onFiles`. Folders cannot be read as one document, so they are skipped with a message that points to the volume dialog.
 */
export function useFileDrop(enabled: boolean, onFiles: (files: File[]) => void) {
  const [dragging, setDragging] = useState(false);
  const handler = useRef(onFiles);
  useEffect(() => { handler.current = onFiles; });

  useEffect(() => {
    if (!enabled) return;
    let depth = 0;
    const hasFiles = (e: DragEvent) => !!e.dataTransfer && [...e.dataTransfer.types].includes("Files");
    const enter = (e: DragEvent) => { if (!hasFiles(e)) return; e.preventDefault(); depth += 1; setDragging(true); };
    const over = (e: DragEvent) => { if (!hasFiles(e)) return; e.preventDefault(); if (e.dataTransfer) e.dataTransfer.dropEffect = "copy"; };
    const leave = (e: DragEvent) => { if (!hasFiles(e)) return; depth = Math.max(0, depth - 1); if (depth === 0) setDragging(false); };
    const drop = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      depth = 0;
      setDragging(false);
      const dt = e.dataTransfer;
      if (!dt) return;
      const files: File[] = [];
      let folders = 0;
      for (const item of [...dt.items]) { // the list is only readable during the event
        if (item.kind !== "file") continue;
        if (item.webkitGetAsEntry()?.isDirectory) { folders += 1; continue; }
        const f = item.getAsFile();
        if (f) files.push(f);
      }
      if (folders > 0) toast.warning(folders === 1 ? "A folder cannot be uploaded." : `${folders} folders cannot be uploaded.`, { description: "Drop files, or use From volume path to add a whole folder of documents." });
      if (files.length > 0) handler.current(files);
    };
    window.addEventListener("dragenter", enter);
    window.addEventListener("dragover", over);
    window.addEventListener("dragleave", leave);
    window.addEventListener("drop", drop);
    return () => {
      window.removeEventListener("dragenter", enter);
      window.removeEventListener("dragover", over);
      window.removeEventListener("dragleave", leave);
      window.removeEventListener("drop", drop);
      setDragging(false);
    };
  }, [enabled]);

  return dragging;
}

/** Full-area message while files are held over the page. It never takes pointer events, so the drop reaches the window listener. */
export function DropOverlay({ projectName }: { projectName: string }) {
  return (
    <div role="status" className="pointer-events-none fixed inset-0 z-[60] flex items-center justify-center bg-[var(--overlay)] p-6 backdrop-blur-[2px]">
      <div className="flex max-w-[440px] flex-col items-center gap-3 rounded-2xl border-2 border-dashed border-[var(--accent)] bg-[var(--panel)] px-10 py-9 text-center shadow-[var(--shadow-menu)]">
        <IconTile icon={<UploadCloud />} hue="violet" />
        <div className="text-[18px] font-semibold">Drop files to add them</div>
        <div className="text-[var(--muted)]">They are stored in {projectName} and shown in the upload queue.</div>
      </div>
    </div>
  );
}

function ProcessNote({ project }: { project: ProjectRecord }) {
  const s = project.settings;
  const parts = [s.default_schema && "schema", s.default_taxonomy && "taxonomy", s.default_policy && "decision policy"].filter(Boolean);
  const settings = projectHref(project.id, "settings");
  return parts.length > 0 ? (
    <p className="text-[12px] text-[var(--muted)]">Processing uses the project defaults: {parts.join(", ")}. <Link href={settings} className="text-[var(--link)] hover:underline">Change defaults</Link></p>
  ) : (
    <p className="text-[12px] text-[var(--warn)]">No default schema, taxonomy or decision policy is set, so documents are only parsed. <Link href={settings} className="underline">Set defaults in Settings</Link></p>
  );
}

/**
 * The ways to add documents: choose files, a path in a catalog volume, a URL, or drop files anywhere on the page. It is the empty state of
 * the tab (`big`) and a one row strip above the queue once documents exist. Also holds the "Process after upload" switch.
 */
export function AddDocuments({ big, project, rules, canRun, processAfter, onProcessAfter, onFiles, onVolume, onUrl, learnMore }: {
  big: boolean;
  project: ProjectRecord;
  rules: UploadRules;
  canRun: boolean;
  processAfter: boolean;
  onProcessAfter: (on: boolean) => void;
  onFiles: (files: File[]) => void;
  onVolume: () => void;
  onUrl: () => void;
  /** Shown at the bottom of the empty state; the toolbar carries it once documents exist. */
  learnMore?: ReactNode;
}) {
  const picker = useRef<HTMLInputElement>(null);
  const reason = canRun ? undefined : "Your role cannot add documents";
  const choose = (
    <>
      <input ref={picker} type="file" multiple hidden accept={rules.accept} aria-label="Choose files to upload" tabIndex={-1}
        onChange={(e) => { const list = [...(e.target.files ?? [])]; e.target.value = ""; if (list.length > 0) onFiles(list); }} />
      <Button variant="primary" icon={<UploadCloud />} disabled={!canRun} title={reason} onClick={() => picker.current?.click()}>Choose files</Button>
      <Button icon={<FolderOpen />} disabled={!canRun} title={reason} onClick={onVolume}>From volume path</Button>
      <Button icon={<Link2 />} disabled={!canRun} title={reason} onClick={onUrl}>From URL</Button>
    </>
  );
  const process = <Check checked={processAfter} onChange={onProcessAfter} disabled={!canRun}>Process after upload</Check>;

  if (!big) {
    return (
      <section role="group" aria-label="Add documents" className="flex flex-col gap-2 rounded-xl border border-dashed border-[var(--control-border)] bg-[var(--surface-1)] px-4 py-3">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          <div className="flex min-w-0 items-center gap-3">
            <IconTile icon={<UploadCloud />} hue="violet" size="sm" />
            <div className="min-w-0">
              <div className="font-medium">Add documents</div>
              <div className="text-[12px] text-[var(--muted)]">Drop files anywhere on this page{rules.maxBytes ? `, up to ${fmtBytes(rules.maxBytes)} each` : ""}.</div>
            </div>
          </div>
          <div className="flex flex-1 flex-wrap items-center justify-end gap-2">{process}{choose}</div>
        </div>
        <ProcessNote project={project} />
      </section>
    );
  }

  return (
    <section role="group" aria-label="Add documents" className="flex flex-col items-center gap-4 rounded-2xl border-2 border-dashed border-[var(--control-border)] bg-[var(--surface-1)] px-6 py-12 text-center">
      <IconTile icon={<UploadCloud />} hue="violet" size="lg" />
      <div className="max-w-[520px]">
        <h2 className="text-[18px] font-semibold tracking-tight">Add your first documents</h2>
        <p className="mt-1 text-[var(--muted)]">Drop files anywhere on this page, or add them from a file, a catalog volume or a URL. Identical files are stored once.</p>
      </div>
      <div className="flex flex-wrap items-center justify-center gap-2">{choose}</div>
      {process}
      <ProcessNote project={project} />
      {rules.formats.length > 0 && (
        <div className="flex max-w-[640px] flex-col items-center gap-2">
          <div className="flex flex-wrap justify-center gap-1.5">
            {rules.formats.map((f) => <Badge key={f.kind}><span title={f.extensions.map((e) => `.${e}`).join(" ")}>{f.label}</span></Badge>)}
          </div>
          {rules.maxBytes ? <div className="text-[12px] text-[var(--muted)]">Up to {fmtBytes(rules.maxBytes)} per file.</div> : null}
        </div>
      )}
      {learnMore}
    </section>
  );
}
