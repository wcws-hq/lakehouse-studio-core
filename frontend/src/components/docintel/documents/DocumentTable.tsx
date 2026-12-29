// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, type MouseEvent, type ReactNode } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Download, ExternalLink, File as FileGeneric, FileCode, FileImage, FileSpreadsheet, FileText, Mail, MoreHorizontal, Presentation, RefreshCw, Trash2, type LucideIcon } from "lucide-react";
import { IconButton, Menu, Table, type Column, type MenuEntry, type SortState } from "@/components/shell";
import { Check } from "@/components/admin/ui";
import type { ExportFrame } from "@/components/export/client";
import { originalUrl } from "../api";
import { projectHref } from "../ProjectShell";
import { ConfidenceBar, StatusChip, fmtBytes, leafLabel, statusLabel, whenShort } from "../ui";
import type { DocumentRow } from "../types";

const stop = (e: MouseEvent) => e.stopPropagation();

function mimeIcon(mime: string, filename: string): LucideIcon {
  const m = mime.toLowerCase();
  if (m.startsWith("image/")) return FileImage;
  if (m.includes("spreadsheet") || m.includes("csv") || m.includes("excel")) return FileSpreadsheet;
  if (m.includes("presentation") || m.includes("powerpoint")) return Presentation;
  if (m.includes("html") || m.includes("markdown") || m.includes("json") || m.includes("xml")) return FileCode;
  if (m.startsWith("message/") || filename.toLowerCase().endsWith(".eml")) return Mail;
  if (m.includes("pdf") || m.includes("word") || m.startsWith("text/")) return FileText;
  return FileGeneric;
}

/** The newest run's state next to the document's own: "Processed" once a run succeeded, otherwise the run's status. */
function RunChip({ doc }: { doc: DocumentRow }) {
  const run = doc.latest?.status;
  if (!run) return null;
  return <StatusChip status={run} label={run === "succeeded" ? "Processed" : undefined} />;
}

function downloadOriginal(doc: DocumentRow) {
  const a = document.createElement("a");
  a.href = originalUrl(doc.id);
  a.download = doc.filename;
  a.rel = "noopener";
  document.body.appendChild(a);
  a.click();
  a.remove();
}

type SortValue = string | number | null;
const SORT_VALUE: Record<string, (d: DocumentRow) => SortValue> = {
  name: (d) => d.filename.toLowerCase(),
  status: (d) => d.status,
  pages: (d) => d.pages,
  language: (d) => d.language,
  class: (d) => d.latest?.label?.toLowerCase() ?? null,
  confidence: (d) => d.latest?.confidence ?? null,
  decision: (d) => d.latest?.outcome ?? null,
  size: (d) => d.size,
  uploaded: (d) => Date.parse(d.created_at) || null,
};

/** Sorts one page of rows on the client. Rows without a value stay at the bottom in either direction. */
export function sortRows(rows: DocumentRow[], sort: SortState | null): DocumentRow[] {
  const value = sort ? SORT_VALUE[sort.key] : undefined;
  if (!sort || !value) return rows;
  const sign = sort.dir === "asc" ? 1 : -1;
  return rows.slice().sort((a, b) => {
    const x = value(a);
    const y = value(b);
    if (x === null || y === null) return x === y ? 0 : x === null ? 1 : -1;
    return (typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y))) * sign;
  });
}

/** The visible rows as a table of plain values for the Download menu. */
export function documentFrame(rows: DocumentRow[], queueName: (id: string) => string): ExportFrame {
  return {
    columns: [
      { name: "filename", type: "VARCHAR" }, { name: "status", type: "VARCHAR" }, { name: "pages", type: "BIGINT" }, { name: "language", type: "VARCHAR" },
      { name: "class", type: "VARCHAR" }, { name: "confidence", type: "DOUBLE" }, { name: "decision", type: "VARCHAR" }, { name: "queue", type: "VARCHAR" },
      { name: "size", type: "BIGINT" }, { name: "uploaded_at", type: "TIMESTAMP" },
    ],
    rows: rows.map((d) => [
      d.filename,
      d.latest ? `${statusLabel(d.status)}, ${statusLabel(d.latest.status)}` : statusLabel(d.status),
      d.pages, d.language, d.latest?.label ?? null, d.latest?.confidence ?? null,
      d.latest?.outcome ? statusLabel(d.latest.outcome) : null,
      d.latest?.queue_id ? queueName(d.latest.queue_id) : null,
      d.size, d.created_at,
    ]),
  };
}

/** The documents of the current page: select, open, sort and act on each row. */
export function DocumentTable({ rows, loading, projectId, queueName, selected, onToggle, onToggleAll, sort, onSort, canRun, canManage, onRerun, onDelete, empty }: {
  rows: DocumentRow[];
  loading: boolean;
  projectId: string;
  queueName: (id: string) => string;
  selected: ReadonlySet<string>;
  onToggle: (id: string) => void;
  onToggleAll: (on: boolean) => void;
  sort: SortState | null;
  onSort: (s: SortState) => void;
  canRun: boolean;
  canManage: boolean;
  onRerun: (doc: DocumentRow) => void;
  onDelete: (doc: DocumentRow) => void;
  empty: ReactNode;
}) {
  const router = useRouter();
  const allSelected = rows.length > 0 && rows.every((d) => selected.has(d.id));

  const columns = useMemo<Column<DocumentRow>[]>(() => [
    { key: "select", width: "40px", header: (
      <span onClick={stop}><Check checked={allSelected} disabled={rows.length === 0} onChange={onToggleAll}><span className="sr-only">Select all documents on this page</span></Check></span>
    ), cell: (d) => (
      <span onClick={stop}><Check checked={selected.has(d.id)} onChange={() => onToggle(d.id)}><span className="sr-only">Select {d.filename}</span></Check></span>
    ) },
    { key: "name", header: "Document", sortable: true, className: "min-w-[220px]", cell: (d) => {
      const Icon = mimeIcon(d.mime, d.filename);
      const failure = d.status === "failed" ? d.error?.message : null;
      return (
        <div className="flex min-w-0 items-center gap-2">
          <Icon size={16} className="shrink-0 text-[var(--muted)]" aria-hidden />
          <div className="min-w-0">
            <Link href={projectHref(projectId, "documents", d.id)} onClick={stop} title={d.filename} className="block truncate font-medium text-[var(--link)] hover:underline">{d.filename}</Link>
            {failure && <div className="truncate text-[12px] text-[var(--err)]" title={failure}>{failure}</div>}
          </div>
        </div>
      );
    } },
    { key: "status", header: "Status", width: "190px", sortable: true, cell: (d) => <span className="inline-flex items-center gap-1"><StatusChip status={d.status} /><RunChip doc={d} /></span> },
    { key: "pages", header: "Pages", width: "60px", align: "right", sortable: true, cell: (d) => <span className="tabular-nums">{d.pages ?? "-"}</span> },
    { key: "language", header: "Language", width: "82px", sortable: true, cell: (d) => d.language ?? <span className="text-[var(--faint)]">-</span> },
    { key: "class", header: "Class", width: "140px", sortable: true, cell: (d) => {
      const label = d.latest?.label;
      if (!label) return <span className="text-[var(--faint)]">-</span>;
      return (
        <span className="inline-flex min-w-0 items-baseline gap-1.5">
          <span className="truncate" title={label}>{leafLabel(label)}</span>
          <span className="shrink-0 text-[12px]"><ConfidenceBar compact value={d.latest?.label_confidence} label="Label confidence" /></span>
        </span>
      );
    } },
    { key: "confidence", header: "Confidence", width: "92px", sortable: true, cell: (d) => <ConfidenceBar compact value={d.latest?.confidence} label="Overall confidence" /> },
    { key: "decision", header: "Decision", width: "116px", sortable: true, cell: (d) => <StatusChip status={d.latest?.outcome} /> },
    { key: "queue", header: "Review queue", width: "120px", cell: (d) => {
      const id = d.latest?.queue_id;
      return id ? <Link href={projectHref(projectId, "review", id)} onClick={stop} title={queueName(id)} className="block truncate text-[var(--link)] hover:underline">{queueName(id)}</Link> : <span className="text-[var(--faint)]">-</span>;
    } },
    { key: "size", header: "Size", width: "70px", align: "right", sortable: true, cell: (d) => <span className="tabular-nums">{fmtBytes(d.size)}</span> },
    { key: "uploaded", header: "Uploaded", width: "124px", sortable: true, cell: (d) => (
      <>
        <div className="truncate" title={d.created_at}>{whenShort(d.created_at)}</div>
        <div className="truncate text-[12px] text-[var(--muted)]" title={d.created_by}>{d.created_by || "-"}</div>
      </>
    ) },
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "56px", align: "right", cell: (d) => {
      const items: MenuEntry[] = [
        { label: "Open", icon: <ExternalLink />, href: projectHref(projectId, "documents", d.id) },
        { label: "Download original", icon: <Download />, disabled: d.status === "purged", onSelect: () => downloadOriginal(d) },
        { type: "separator" },
        { label: "Re-run with other versions", icon: <RefreshCw />, disabled: !canRun || d.status === "purged", onSelect: () => onRerun(d) },
        { label: "Delete", icon: <Trash2 />, danger: true, disabled: !canManage, onSelect: () => onDelete(d) },
      ];
      return <span onClick={stop}><Menu align="end" items={items} trigger={<IconButton size="sm" label={`Actions for ${d.filename}`} icon={<MoreHorizontal />} />} /></span>;
    } },
  ], [allSelected, rows.length, selected, projectId, queueName, canRun, canManage, onToggle, onToggleAll, onRerun, onDelete]);

  return (
    <Table columns={columns} rows={rows} rowKey={(d) => d.id} loading={loading} sort={sort} onSort={onSort} minWidth={1312} empty={empty}
      onRowClick={(d) => router.push(projectHref(projectId, "documents", d.id))} rowClassName={(d) => (selected.has(d.id) ? "bg-[var(--selected)]" : undefined)} />
  );
}
