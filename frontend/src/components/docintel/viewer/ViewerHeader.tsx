// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ChevronLeft, ChevronRight, ClipboardCheck, Download, FileText, MoreVertical, Play, ScanLine, Trash2 } from "lucide-react";
import { Badge, Breadcrumb, Button, IconButton, IconTile, Menu, Tooltip, buttonClass, copyText, toast } from "@/components/shell";
import { LearnMore } from "@/components/help/LearnMore";
import { ConfirmDialog } from "@/components/ml/ui";
import { originalUrl, send, useDocAccess } from "../api";
import { projectCrumbs, useProjectCtx } from "../ProjectShell";
import { StatusChip, fmtBytes } from "../ui";
import type { DocumentRow, Page, RunRecord } from "../types";
import { useResource } from "./data";
import { RunSelector } from "./RunSelector";

const WINDOW = 500;
const MAX_OFFSET = 9 * WINDOW;

/** The documents before and after this one in the project list (newest first, as the Documents tab lists them), found by paging until it shows up. */
function useNeighbors(projectId: string, documentId: string) {
  const [offset, setOffset] = useState(0);
  const res = useResource<Page<DocumentRow>>(`/api/docintel/projects/${encodeURIComponent(projectId)}/documents?limit=500&offset=${offset}`);
  const items = res.data?.items ?? [];
  const index = items.findIndex((d) => d.id === documentId);
  const more = res.data !== null && index < 0 && offset < MAX_OFFSET && offset + WINDOW < res.data.total;
  // eslint-disable-next-line react-hooks/set-state-in-effect -- continues the search for this document in the next window of the list
  useEffect(() => { if (more) setOffset((o) => o + WINDOW); }, [more]);
  return {
    prev: index > 0 ? items[index - 1].id : null,
    next: index >= 0 && index < items.length - 1 ? items[index + 1].id : null,
    position: index >= 0 && res.data ? { at: offset + index + 1, total: res.data.total } : null,
  };
}

/** Title block of the document page: breadcrumb, file name and status, the run being shown, and the actions on the document. */
export function ViewerHeader({ record, runs, runId, onPickRun, onRerun, onReparse }: {
  record: DocumentRow; runs: RunRecord[]; runId: string | null; onPickRun: (id: string) => void; onRerun: () => void; onReparse: () => void;
}) {
  const { project, reload } = useProjectCtx();
  const router = useRouter();
  const access = useDocAccess();
  const [confirmDelete, setConfirmDelete] = useState(false);
  const { prev, next, position } = useNeighbors(project.id, record.id);
  const latest = record.latest;
  const canRun = access?.run === true && record.status !== "parsing" && record.status !== "purged";

  return (
    <header className="mb-3 shrink-0">
      <Breadcrumb items={projectCrumbs(project, { label: "Documents", segment: "documents" }, record.filename)} className="mb-2" />
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <IconTile icon={<FileText />} hue="blue" />
        <h1 className="min-w-0 max-w-[44ch] truncate text-[18px] font-semibold leading-7 tracking-[-0.01em]" title={record.filename}>{record.filename}</h1>
        <StatusChip status={record.status} />
        {record.pages != null && <Badge>{record.pages} {record.pages === 1 ? "page" : "pages"}</Badge>}
        {record.language && <Badge>{record.language}</Badge>}
        <span className="text-[12px] text-[var(--muted)]">{fmtBytes(record.size)}</span>
        {position && <span className="text-[12px] text-[var(--faint)]">{position.at} of {position.total}</span>}
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <LearnMore doc="docintel" anchor="documents-and-parsing" />
          <div className="flex items-center" role="group" aria-label="Other documents">
            {prev ? (
              <Tooltip label="Previous document"><Link href={`/docintel/${encodeURIComponent(project.id)}/documents/${encodeURIComponent(prev)}`} aria-label="Previous document" className={buttonClass("ghost", "md", "size-8 px-0 [&_svg]:size-4")}><ChevronLeft /></Link></Tooltip>
            ) : <IconButton label="Previous document" icon={<ChevronLeft />} disabled />}
            {next ? (
              <Tooltip label="Next document"><Link href={`/docintel/${encodeURIComponent(project.id)}/documents/${encodeURIComponent(next)}`} aria-label="Next document" className={buttonClass("ghost", "md", "size-8 px-0 [&_svg]:size-4")}><ChevronRight /></Link></Tooltip>
            ) : <IconButton label="Next document" icon={<ChevronRight />} disabled />}
          </div>
          <a href={originalUrl(record.id)} download={record.filename} className={buttonClass("default", "md", "[&_svg]:size-4")}><Download />Download original</a>
          {latest?.review_item_id && latest.queue_id && (
            <Button href={`/docintel/${encodeURIComponent(project.id)}/review/${encodeURIComponent(latest.queue_id)}?item=${encodeURIComponent(latest.review_item_id)}`} icon={<ClipboardCheck />}>Open in review</Button>
          )}
          <Button variant="primary" icon={<Play />} disabled={!canRun} title={access && !access.run ? "Your role cannot run documents" : undefined} onClick={onRerun}>Re-run</Button>
          <Menu align="end" trigger={<IconButton label="More actions" icon={<MoreVertical />} />} items={[
            { label: "Re-parse with other options", icon: <ScanLine />, disabled: !canRun, onSelect: onReparse },
            { label: "Copy document ID", onSelect: () => void copyText(record.id, "Document ID") },
            { type: "separator" },
            { label: "Delete document", icon: <Trash2 />, danger: true, disabled: access?.manage !== true, onSelect: () => setConfirmDelete(true) },
          ]} />
        </div>
      </div>
      <div className="mt-2.5 flex flex-wrap items-center gap-2">
        <span className="text-[12px] text-[var(--muted)]">Results of</span>
        <RunSelector runs={runs} value={runId} onChange={onPickRun} />
      </div>
      {confirmDelete && (
        <ConfirmDialog title="Delete this document" confirmLabel="Delete" onCancel={() => setConfirmDelete(false)}
          message={<>Delete <strong>{record.filename}</strong>? Its stored file, parsed text, runs and results are removed. This cannot be undone.</>}
          onConfirm={async () => {
            await send("DELETE", `/api/docintel/documents/${encodeURIComponent(record.id)}`);
            toast.success(`Deleted ${record.filename}`);
            reload();
            router.push(`/docintel/${encodeURIComponent(project.id)}/documents`);
          }} />
      )}
    </header>
  );
}
